"""Controlled comparison of person-tracker variants on synthetic, labelled scenes.

The scenes are SYNTHETIC: simulated workers walking with changing velocities, crossing paths, occlusion bursts, a
detector with positional noise, misses, confidence drops under occlusion and false positives. They are not footage
and say nothing about the detector's accuracy; they isolate the *association* step, where ground-truth identities are
known exactly. Output: reports/tracker_benchmark.json and the summary table printed to stdout.

Usage (from backend/): python scripts/tracker_benchmark.py [--seeds 20] [--frames 300]
"""

from __future__ import annotations

import argparse
import itertools
import json
import os
import platform
import statistics
import sys
import time
from collections import defaultdict
from dataclasses import dataclass

import numpy as np
from scipy.optimize import linear_sum_assignment  # evaluation matching

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.core.logging import logger  # noqa: E402
from app.schemas.detection import BoundingBox, DetectedObject  # noqa: E402
from app.services import tracker_service  # noqa: E402
from app.services.tracker_service import TrackerService, _iou  # noqa: E402

PIPELINE_THRESHOLD = 0.5  # MODEL_CONFIDENCE_THRESHOLD in app/core/config.py
LOW_BAND = (0.25, PIPELINE_THRESHOLD)
BOX_W, BOX_H = 0.06, 0.18


# --------------------------------------------------------------------------- previous tracker (baseline)
class LegacyTracker:
    """The previous implementation, copied verbatim in behaviour: detections are matched one at a time in the order
    the detector emitted them, each to the best still-unmatched same-class track (IoU against the track's last box,
    no motion model)."""

    def __init__(self, iou_threshold: float = 0.3, max_age: int = 30) -> None:
        self.iou_threshold, self.max_age = iou_threshold, max_age
        self.tracks: dict[str, dict] = {}
        self.counter = itertools.count(1)

    def update(self, detections: list[DetectedObject]) -> list[DetectedObject]:
        unmatched = set(self.tracks)
        for det in detections:
            best_id, best_iou = None, 0.0
            for tid in unmatched:
                if self.tracks[tid]["cls"] != det.class_name:
                    continue
                score = _iou(self.tracks[tid]["bbox"], det.bbox.model_dump())
                if score > best_iou:
                    best_id, best_iou = tid, score
            if best_id is not None and best_iou >= self.iou_threshold:
                self.tracks[best_id].update(bbox=det.bbox.model_dump(), age=0)
                det.track_id = best_id
                unmatched.discard(best_id)
            else:
                new_id = f"L-{next(self.counter)}"
                self.tracks[new_id] = {"cls": det.class_name, "bbox": det.bbox.model_dump(), "age": 0}
                det.track_id = new_id
        for tid in unmatched:
            self.tracks[tid]["age"] += 1
        for tid in [t for t, v in self.tracks.items() if v["age"] > self.max_age]:
            del self.tracks[tid]
        return detections


def greedy_match(track_boxes, det_boxes, threshold):
    """Global greedy alternative: all pairs above the threshold in descending IoU order, each side used once."""
    pairs = sorted(
        (-_iou(t, d), ti, di) for ti, t in enumerate(track_boxes) for di, d in enumerate(det_boxes)
    )
    used_t, used_d, out = set(), set(), []
    for neg, ti, di in pairs:
        if -neg < threshold or -neg <= 0 or ti in used_t or di in used_d:
            continue
        used_t.add(ti)
        used_d.add(di)
        out.append((ti, di))
    return out


# --------------------------------------------------------------------------- synthetic scenes
@dataclass
class Scene:
    gt: list[list[tuple[int, dict]]]  # per frame: (worker id, box)
    detections: list[list[tuple[float, dict]]]  # per frame: (confidence, box), detector order (by confidence)


def make_scene(rng: np.random.Generator, workers: int, frames: int) -> Scene:
    pos = rng.uniform([0.05, 0.05], [0.95 - BOX_W, 0.95 - BOX_H], size=(workers, 2))
    speed = rng.uniform(0.002, 0.012, size=workers)
    angle = rng.uniform(0, 2 * np.pi, size=workers)
    occluded = np.zeros(workers, dtype=int)
    gt, dets = [], []
    for _ in range(frames):
        turn = rng.random(workers) < 0.02
        angle[turn] = rng.uniform(0, 2 * np.pi, size=turn.sum())
        vel = np.stack([np.cos(angle), np.sin(angle)], axis=1) * speed[:, None]
        pos += vel
        for axis, limit in ((0, 1 - BOX_W), (1, 1 - BOX_H)):  # bounce off the frame edges
            out = (pos[:, axis] < 0) | (pos[:, axis] > limit)
            pos[:, axis] = np.clip(pos[:, axis], 0, limit)
            angle[out] = (np.pi - angle[out]) if axis == 0 else -angle[out]
        start = (occluded == 0) & (rng.random(workers) < 0.01)
        occluded[start] = rng.integers(3, 21, size=start.sum())

        frame_gt, frame_det = [], []
        for w in range(workers):
            box = {"x": float(pos[w, 0]), "y": float(pos[w, 1]), "w": BOX_W, "h": BOX_H}
            frame_gt.append((w, box))
            if occluded[w] > 0:
                occluded[w] -= 1
                if rng.random() < 0.7:
                    continue  # fully hidden
                conf = rng.uniform(0.25, 0.5)  # partly hidden: detected, but below the pipeline threshold
            elif rng.random() < 0.03:
                continue  # ordinary miss
            else:
                conf = rng.uniform(0.55, 0.95)
            noisy = {
                "x": box["x"] + rng.normal(0, 0.004),
                "y": box["y"] + rng.normal(0, 0.004),
                "w": BOX_W * rng.normal(1, 0.03),
                "h": BOX_H * rng.normal(1, 0.03),
            }
            frame_det.append((float(conf), noisy))
        for _ in range(rng.poisson(0.3)):  # false positives
            x, y = rng.uniform(0, 1 - BOX_W), rng.uniform(0, 1 - BOX_H)
            frame_det.append((float(rng.uniform(0.3, 0.7)), {"x": x, "y": y, "w": BOX_W, "h": BOX_H}))
        frame_det.sort(key=lambda d: -d[0])
        gt.append(frame_gt)
        dets.append(frame_det)
    return Scene(gt, dets)


def to_objects(frame: list[tuple[float, dict]], min_conf: float) -> list[DetectedObject]:
    out = []
    for conf, b in frame:
        if conf < min_conf:
            continue
        clipped = {k: float(min(1.0, max(0.0, v))) for k, v in b.items()}
        out.append(DetectedObject(class_id=0, class_name="person", confidence=conf, bbox=BoundingBox(**clipped)))
    return out


# --------------------------------------------------------------------------- metrics
def evaluate(scene: Scene, outputs: list[list[DetectedObject]]) -> dict:
    """CLEAR-MOT (MOTA, ID switches) and IDF1, matching ground truth to tracked boxes at IoU >= 0.5 per frame."""
    fn = fp = idsw = gt_total = hyp_total = 0
    last_hyp: dict[int, str] = {}
    pair_counts: dict[tuple[int, str], int] = defaultdict(int)
    hyp_ids_per_gt: dict[int, set] = defaultdict(set)
    all_hyp_ids: set[str] = set()
    for frame_gt, frame_out in zip(scene.gt, outputs, strict=True):
        hyps = [d for d in frame_out if d.track_id]
        gt_total += len(frame_gt)
        hyp_total += len(hyps)
        all_hyp_ids.update(d.track_id for d in hyps)
        if frame_gt and hyps:
            iou = np.array([[_iou(g, h.bbox.model_dump()) for h in hyps] for _, g in frame_gt])
            rows, cols = linear_sum_assignment(-iou)
            matched = [(r, c) for r, c in zip(rows, cols, strict=True) if iou[r, c] >= 0.5]
        else:
            matched = []
        for r, c in matched:
            gid, hid = frame_gt[r][0], hyps[c].track_id
            if gid in last_hyp and last_hyp[gid] != hid:
                idsw += 1
            last_hyp[gid] = hid
            pair_counts[(gid, hid)] += 1
            hyp_ids_per_gt[gid].add(hid)
        fn += len(frame_gt) - len(matched)
        fp += len(hyps) - len(matched)

    gids = sorted({g for g, _ in pair_counts})
    hids = sorted({h for _, h in pair_counts})
    idtp = 0
    if gids and hids:
        m = np.zeros((len(gids), len(hids)))
        for (g, h), n in pair_counts.items():
            m[gids.index(g), hids.index(h)] = n
        r, c = linear_sum_assignment(-m)
        idtp = int(m[r, c].sum())
    workers = len({g for frame in scene.gt for g, _ in frame})
    return {
        "mota": 1 - (fn + fp + idsw) / gt_total,
        "idf1": 2 * idtp / (gt_total + hyp_total),
        "id_switches": idsw,
        "ids_per_worker": statistics.mean(len(hyp_ids_per_gt[g]) for g in range(workers)),
        "unique_tracks_per_worker": len(all_hyp_ids) / workers,
        "false_positives": fp,
        "misses": fn,
    }


DEFAULT = "motion + optimal + confirmation min_hits=2 (default)"
VARIANTS = {
    "previous (sequential, last box)": lambda: (LegacyTracker(), PIPELINE_THRESHOLD, None),
    "optimal matching, last box": lambda: (TrackerService("bench", use_motion=False, min_hits=1), PIPELINE_THRESHOLD, None),
    "greedy global matching + motion": lambda: (TrackerService("bench", min_hits=1), PIPELINE_THRESHOLD, greedy_match),
    "optimal matching + motion": lambda: (TrackerService("bench", min_hits=1), PIPELINE_THRESHOLD, None),
    "motion + optimal + low-confidence stage (detector at 0.25)": lambda: (
        TrackerService("bench", min_hits=1, low_confidence_band=LOW_BAND),
        LOW_BAND[0],
        None,
    ),
    DEFAULT: lambda: (TrackerService("bench", min_hits=2), PIPELINE_THRESHOLD, None),
    "motion + optimal + confirmation min_hits=3": lambda: (TrackerService("bench", min_hits=3), PIPELINE_THRESHOLD, None),
    "default + low-confidence stage (detector at 0.25)": lambda: (
        TrackerService("bench", min_hits=2, low_confidence_band=LOW_BAND),
        LOW_BAND[0],
        None,
    ),
}


def run_variant(name: str, scene: Scene) -> dict:
    tracker, min_conf, matcher = VARIANTS[name]()
    original = tracker_service.match_by_iou
    if matcher is not None:
        tracker_service.match_by_iou = matcher
    try:
        outputs = [tracker.update(to_objects(frame, min_conf)) for frame in scene.detections]
    finally:
        tracker_service.match_by_iou = original
    return evaluate(scene, outputs)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--seeds", type=int, default=20)
    parser.add_argument("--frames", type=int, default=300)
    parser.add_argument("--densities", type=int, nargs="+", default=[4, 8, 12])
    parser.add_argument("--output", default=os.path.join(os.path.dirname(__file__), "..", "reports", "tracker_benchmark.json"))
    args = parser.parse_args()
    started = time.perf_counter()
    logger.remove()  # per-track expiry messages are DEBUG; keep the benchmark output readable
    logger.add(sys.stderr, level="WARNING")

    results: dict = {}
    for workers in args.densities:
        per_variant: dict[str, list[dict]] = {name: [] for name in VARIANTS}
        for seed in range(args.seeds):
            scene = make_scene(np.random.default_rng(1000 * workers + seed), workers, args.frames)
            for name in VARIANTS:
                per_variant[name].append(run_variant(name, scene))
        summary = {}
        for name, runs in per_variant.items():
            summary[name] = {
                metric: {"mean": statistics.mean(r[metric] for r in runs), "sd": statistics.stdev(r[metric] for r in runs)}
                for metric in runs[0]
            }
        base, new = per_variant["previous (sequential, last box)"], per_variant[DEFAULT]
        summary["paired: default minus previous"] = {
            metric: {
                "mean_diff": statistics.mean(n[metric] - b[metric] for n, b in zip(new, base, strict=True)),
                "scenes_better": sum(
                    (n[metric] < b[metric]) if metric in ("id_switches", "ids_per_worker", "unique_tracks_per_worker", "false_positives")
                    else (n[metric] > b[metric]) for n, b in zip(new, base, strict=True)
                ),
                "scenes_equal": sum(n[metric] == b[metric] for n, b in zip(new, base, strict=True)),
            }
            for metric in ("mota", "idf1", "id_switches", "ids_per_worker", "unique_tracks_per_worker", "false_positives")
        }
        results[f"{workers}_workers"] = summary
        print(f"\n{workers} workers, {args.seeds} scenes x {args.frames} frames")
        for name in VARIANTS:
            s = summary[name]
            print(
                f"  {name:60s} IDF1 {s['idf1']['mean']:.3f}  MOTA {s['mota']['mean']:.3f}  IDSW {s['id_switches']['mean']:6.1f}"
                f"  IDs/worker {s['ids_per_worker']['mean']:.2f}  tracks/worker {s['unique_tracks_per_worker']['mean']:.2f}"
                f"  FP {s['false_positives']['mean']:6.1f}  FN {s['misses']['mean']:6.1f}"
            )

    report = {
        "data": "synthetic scenes (see make_scene); not camera footage",
        "settings": {"seeds": args.seeds, "frames": args.frames, "pipeline_threshold": PIPELINE_THRESHOLD,
                     "low_band": LOW_BAND, "eval_iou": 0.5},
        "results": results,
        "environment": {"python": platform.python_version(), "seconds": round(time.perf_counter() - started, 1)},
    }
    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2)


if __name__ == "__main__":
    main()
