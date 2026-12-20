"""
Tracker Service: assigns stable track IDs to detections across frames, records motion history and persists
TrackingSession rows.

Association, per frame and per class (a hard hat overlapping a person must never inherit the person's ID):

1. Each track's box is predicted forward with a constant-velocity model, so a moving worker who is missed for a few
   frames (occlusion, motion blur) can still be re-associated when they reappear further along their path.
2. Detections and predicted tracks are matched with an optimal assignment (Hungarian algorithm, maximum total IoU).
   The result does not depend on the order the detector emitted boxes in; the earlier sequential matcher let the
   first detection claim a track that a later detection overlapped better, which swapped IDs when workers crossed.
3. Optionally (ByteTrack-style), detections in a low-confidence band are matched in a second pass against the
   tracks still unmatched, and never start new tracks. This only has an effect if the detector is configured to
   emit boxes below its normal confidence threshold.
4. A new track stays tentative until it has been matched in ``min_hits`` consecutive frames (default 2); a
   tentative track is dropped the first frame it is missed. Tentative detections carry no track ID and a track
   receives its public ID only when confirmed, so a one-frame false positive never becomes a "worker" or raises an
   incident. ``min_hits=1`` restores immediate IDs.

The choice of these defaults is backed by the controlled comparison in scripts/tracker_benchmark.py
(docs/TRACKING.md).
"""

import itertools
from dataclasses import dataclass, field
from datetime import datetime, timezone

import numpy as np
from scipy.optimize import linear_sum_assignment
from sqlalchemy.orm import Session

from app.core.logging import logger
from app.models.tracking_session import TrackingSession, TrackingSessionStatus
from app.schemas.detection import BoundingBox, DetectedObject

_track_id_counter = itertools.count(1)


def _iou(a: dict, b: dict) -> float:
    ax1, ay1, ax2, ay2 = a["x"], a["y"], a["x"] + a["w"], a["y"] + a["h"]
    bx1, by1, bx2, by2 = b["x"], b["y"], b["x"] + b["w"], b["y"] + b["h"]

    inter_x1, inter_y1 = max(ax1, bx1), max(ay1, by1)
    inter_x2, inter_y2 = min(ax2, bx2), min(ay2, by2)
    inter_area = max(0.0, inter_x2 - inter_x1) * max(0.0, inter_y2 - inter_y1)

    area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
    area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
    union = area_a + area_b - inter_area
    return inter_area / union if union > 0 else 0.0


def match_by_iou(track_boxes: list[dict], det_boxes: list[dict], threshold: float) -> list[tuple[int, int]]:
    """Optimal assignment (maximum total IoU, Hungarian algorithm) between tracks and detections, keeping only
    pairs with IoU >= threshold. Unlike matching detections one at a time, the result does not depend on the order
    the detector emitted the boxes in."""
    if not track_boxes or not det_boxes:
        return []
    iou = np.array([[_iou(t, d) for d in det_boxes] for t in track_boxes])
    rows, cols = linear_sum_assignment(-iou)
    return [(int(r), int(c)) for r, c in zip(rows, cols, strict=True) if iou[r, c] >= threshold and iou[r, c] > 0]


@dataclass
class _ActiveTrack:
    track_id: str | None  # public ID; None while the track is tentative
    class_name: str
    bbox: dict
    age: int = 0  # frames since last matched
    hits: int = 0
    trajectory: list[dict] = field(default_factory=list)
    vx: float = 0.0  # centre velocity, normalised units per frame
    vy: float = 0.0

    def predicted_bbox(self, use_motion: bool) -> dict:
        if not use_motion:
            return self.bbox
        steps = self.age + 1
        return {**self.bbox, "x": self.bbox["x"] + self.vx * steps, "y": self.bbox["y"] + self.vy * steps}

    def absorb(self, bbox: dict, smoothing: float) -> None:
        """Update the box and the velocity estimate (exponential smoothing of the per-frame centre displacement)."""
        steps = self.age + 1
        dx = (bbox["x"] + bbox["w"] / 2 - self.bbox["x"] - self.bbox["w"] / 2) / steps
        dy = (bbox["y"] + bbox["h"] / 2 - self.bbox["y"] - self.bbox["h"] / 2) / steps
        if self.hits <= 1:
            self.vx, self.vy = dx, dy
        else:
            self.vx = smoothing * dx + (1 - smoothing) * self.vx
            self.vy = smoothing * dy + (1 - smoothing) * self.vy
        self.bbox = bbox
        self.age = 0
        self.hits += 1


class TrackerService:
    """One instance per camera stream; tracks are not shared across cameras."""

    def __init__(
        self,
        camera_id: str,
        *,
        iou_threshold: float = 0.3,
        max_age: int = 30,
        use_motion: bool = True,
        velocity_smoothing: float = 0.5,
        low_confidence_band: tuple[float, float] | None = None,
        second_stage_iou: float = 0.5,
        min_hits: int = 2,
    ) -> None:
        if min_hits < 1:
            raise ValueError("min_hits must be at least 1")
        self.camera_id = camera_id
        self.iou_threshold = iou_threshold
        self.max_age = max_age
        self.use_motion = use_motion
        self.velocity_smoothing = velocity_smoothing
        self.low_confidence_band = low_confidence_band
        self.second_stage_iou = second_stage_iou
        self.min_hits = min_hits
        self._tracks: dict[int, _ActiveTrack] = {}  # keyed by an internal serial; public IDs are assigned on confirmation
        self._serial = itertools.count()

    def _is_low(self, det: DetectedObject) -> bool:
        band = self.low_confidence_band
        return band is not None and band[0] <= det.confidence < band[1]

    def update(self, detections: list[DetectedObject], timestamp: datetime | None = None) -> list[DetectedObject]:
        """Mutates and returns ``detections`` with ``.track_id`` populated. A detection has no ID (``None``) when it
        belongs to a still-tentative track (``min_hits`` > 1) or is a low-band detection (``low_confidence_band``
        set) that matches no existing track."""
        ts = timestamp or datetime.now(timezone.utc)
        matched: set[int] = set()

        for class_name in dict.fromkeys(d.class_name for d in detections):
            dets = [d for d in detections if d.class_name == class_name]
            high = [d for d in dets if not self._is_low(d)]
            low = [d for d in dets if self._is_low(d)]
            candidates = [(k, t) for k, t in self._tracks.items() if t.class_name == class_name]

            remaining = self._associate(candidates, high, self.iou_threshold, ts, matched)
            for det in remaining:
                matched.add(self._start_track(det, ts))  # a new track is not "missed" this frame
            if low:
                leftover = [(k, t) for k, t in candidates if k not in matched]
                for det in self._associate(leftover, low, self.second_stage_iou, ts, matched):
                    det.track_id = None

        for key, track in self._tracks.items():
            if key not in matched:
                track.age += 1

        stale = [k for k, t in self._tracks.items() if t.age > (self.max_age if t.track_id else 0)]
        for key in stale:
            track = self._tracks.pop(key)
            if track.track_id:
                logger.debug(f"Track {track.track_id} on camera {self.camera_id} expired after {self.max_age} missed frames")

        return detections

    def _associate(
        self,
        tracks: list[tuple[int, _ActiveTrack]],
        dets: list[DetectedObject],
        threshold: float,
        ts: datetime,
        matched: set[int],
    ) -> list[DetectedObject]:
        """Match ``dets`` to ``tracks``; update matched tracks and return the unmatched detections."""
        if not tracks or not dets:
            return list(dets)
        predicted = [t.predicted_bbox(self.use_motion) for _, t in tracks]
        boxes = [d.bbox.model_dump() for d in dets]
        matched_dets: set[int] = set()
        for ti, di in match_by_iou(predicted, boxes, threshold):
            (key, track), det = tracks[ti], dets[di]
            track.absorb(boxes[di], self.velocity_smoothing)
            track.trajectory.append(self._point(det.bbox, ts))
            if track.track_id is None and track.hits >= self.min_hits:
                track.track_id = self._new_public_id()
            det.track_id = track.track_id
            matched.add(key)
            matched_dets.add(di)
        return [d for i, d in enumerate(dets) if i not in matched_dets]

    def _new_public_id(self) -> str:
        return f"{self.camera_id[:8]}-{next(_track_id_counter)}"

    def _start_track(self, det: DetectedObject, ts: datetime) -> int:
        key = next(self._serial)
        track = _ActiveTrack(
            track_id=self._new_public_id() if self.min_hits <= 1 else None,
            class_name=det.class_name,
            bbox=det.bbox.model_dump(),
            hits=1,
            trajectory=[self._point(det.bbox, ts)],
        )
        self._tracks[key] = track
        det.track_id = track.track_id
        return key

    @staticmethod
    def _point(bbox: BoundingBox, ts: datetime) -> dict:
        return {"x": bbox.x + bbox.w / 2, "y": bbox.y + bbox.h / 2, "t": ts.isoformat()}

    def _confirmed(self) -> list[_ActiveTrack]:
        return [t for t in self._tracks.values() if t.track_id is not None]

    def _find(self, track_id: str) -> _ActiveTrack | None:
        return next((t for t in self._confirmed() if t.track_id == track_id), None)

    def get_trajectory(self, track_id: str) -> list[dict]:
        track = self._find(track_id)
        return track.trajectory if track else []

    def active_track_ids(self) -> list[str]:
        """Confirmed tracks only; tentative tracks have no public ID yet."""
        return [t.track_id for t in self._confirmed()]

    def active_tracks_summary(self) -> list[dict]:
        """Public, broadcast-friendly view of currently active (confirmed) tracks."""
        return [
            {"track_id": t.track_id, "class_name": t.class_name, "bbox": t.bbox, "age": t.age}
            for t in self._confirmed()
        ]

    def reset(self) -> None:
        self._tracks.clear()

    def persist_session(self, db: Session, track_id: str, *, worker_id: str | None = None) -> TrackingSession | None:
        """Upsert a TrackingSession row from this tracker's current state for `track_id`."""
        track = self._find(track_id)
        if track is None:
            return None

        existing = (
            db.query(TrackingSession)
            .filter(
                TrackingSession.camera_id == self.camera_id,
                TrackingSession.track_id == track_id,
                TrackingSession.status == TrackingSessionStatus.ACTIVE,
            )
            .first()
        )
        now = datetime.now(timezone.utc)

        if existing:
            existing.last_seen = now
            existing.trajectory = track.trajectory
            if worker_id:
                existing.worker_id = worker_id
            db.commit()
            db.refresh(existing)
            return existing

        session = TrackingSession(
            camera_id=self.camera_id,
            track_id=track_id,
            class_name=track.class_name,
            worker_id=worker_id,
            status=TrackingSessionStatus.ACTIVE,
            first_seen=now,
            last_seen=now,
            trajectory=track.trajectory,
        )
        db.add(session)
        db.commit()
        db.refresh(session)
        return session


class TrackerRegistry:
    """Holds one TrackerService per camera so callers don't manage lifetimes themselves."""

    def __init__(self) -> None:
        self._trackers: dict[str, TrackerService] = {}

    def get(self, camera_id: str) -> TrackerService:
        if camera_id not in self._trackers:
            self._trackers[camera_id] = TrackerService(camera_id)
        return self._trackers[camera_id]

    def reset(self, camera_id: str) -> None:
        self._trackers.pop(camera_id, None)


tracker_registry = TrackerRegistry()
