"""Measure the served detector on this project's own test split, per source dataset.

The headline mAP@0.50 of 0.744 is the figure published with the pretrained checkpoint. This script measures the
same checkpoint (backend/models/best.pt) on the merged dataset's held-out test split instead, separately for each
source, because the sources differ in a way that decides what a number means:

- ds3 (Construction Site Safety) uses exactly the model's 10-class taxonomy, including the NO-* violation classes,
  but it is very likely part of the checkpoint's training data. Treat its result as an upper bound.
- ds1 and ds2 are independent sources, but they only annotate positive PPE (person, helmet, vest, and masks in
  ds1). They measure the classes they annotate and nothing else; they cannot measure the violation classes.

Each source's labels are remapped from the unified taxonomy to the model's class ids. Classes the model does not
have (gloves, boots, goggles) are dropped, and AP is averaged only over classes the source annotates. Detections
of other classes do not affect those APs.

    python ml/scripts/11_evaluate_served_model.py   (from the repository root, with the backend venv)

Writes ml/runs/served_model_eval/results.json (ignored by git); the summary belongs in docs/MODEL_EVALUATION.md.
"""

import json
import os
import shutil
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))
from common import DATASET_DIR, ML_ROOT, UNIFIED_CLASSES  # noqa: E402

import numpy as np  # noqa: E402
from ultralytics import YOLO  # noqa: E402

# ultralytics 8.3.x computes AP with np.trapz, which NumPy 2.4 removed; np.trapezoid is the same function.
# (Only validation needs it; inference does not.)
if not hasattr(np, "trapz"):
    np.trapz = np.trapezoid

REPO = os.path.dirname(ML_ROOT)
MODEL = os.path.join(REPO, "backend", "models", "best.pt")
WORK = os.path.join(ML_ROOT, "runs", "served_model_eval")
SOURCES = {
    "ds3": "Construction Site Safety (same taxonomy; likely in the checkpoint's training data)",
    "ds1": "independent source; annotates person, helmet, vest, medical mask",
    "ds2": "independent source (Roboflow ppe-6-classes); annotates person, helmet, vest",
}
# unified name -> model name (the model's names differ only in case for two classes)
NAME_MAP = {
    "Person": "Person", "Hardhat": "Hardhat", "NO-Hardhat": "NO-Hardhat", "Safety Vest": "Safety Vest",
    "NO-Safety Vest": "NO-Safety Vest", "Mask": "Mask", "NO-Mask": "NO-Mask", "Safety Cone": "Safety Cone",
    "Machinery": "machinery", "Vehicle": "vehicle",
}


def build_split(source: str, model_ids: dict[str, int]) -> tuple[str, dict[str, int]]:
    """Hard-link this source's test images into WORK/<source>/images with remapped labels; return the data.yaml."""
    root = os.path.join(WORK, source)
    shutil.rmtree(root, ignore_errors=True)
    os.makedirs(os.path.join(root, "images"))
    os.makedirs(os.path.join(root, "labels"))
    img_dir, lbl_dir = os.path.join(DATASET_DIR, "images", "test"), os.path.join(DATASET_DIR, "labels", "test")
    counts: dict[str, int] = {}
    for name in sorted(os.listdir(img_dir)):
        if not name.startswith(source + "_"):
            continue
        stem = os.path.splitext(name)[0]
        lines = []
        label_path = os.path.join(lbl_dir, stem + ".txt")
        if os.path.exists(label_path):
            with open(label_path, encoding="utf-8") as fh:
                for row in fh.read().split("\n"):
                    parts = row.split()
                    if not parts:
                        continue
                    unified = UNIFIED_CLASSES[int(parts[0])]
                    if unified not in NAME_MAP:
                        continue  # gloves / boots / goggles: the model has no such class
                    target = NAME_MAP[unified]
                    counts[target] = counts.get(target, 0) + 1
                    lines.append(" ".join([str(model_ids[target]), *parts[1:5]]))
        src = os.path.join(img_dir, name)
        dst = os.path.join(root, "images", name)
        try:
            os.link(src, dst)
        except OSError:
            shutil.copy2(src, dst)
        with open(os.path.join(root, "labels", stem + ".txt"), "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines))
    yaml_path = os.path.join(root, "data.yaml")
    with open(yaml_path, "w", encoding="utf-8") as fh:
        fh.write(f"path: {root}\ntrain: images\nval: images\nnames:\n")
        for idx in sorted(model_ids.values()):
            fh.write(f"  {idx}: {[n for n, i in model_ids.items() if i == idx][0]}\n")
    return yaml_path, counts


def main() -> None:
    started = time.perf_counter()
    model = YOLO(MODEL)
    model_ids = {name: int(idx) for idx, name in model.names.items()}
    results = {"model": os.path.relpath(MODEL, REPO), "published_map50": 0.744, "sources": {}}
    for source, description in SOURCES.items():
        yaml_path, counts = build_split(source, model_ids)
        images = len(os.listdir(os.path.join(WORK, source, "images")))
        metrics = model.val(data=yaml_path, split="val", imgsz=640, device="cpu", conf=0.001, iou=0.6,
                            plots=False, verbose=False, project=WORK, name=f"{source}_val", exist_ok=True)
        per_class = {model.names[int(c)]: round(float(ap), 4)
                     for c, ap in zip(metrics.box.ap_class_index, metrics.box.ap50)}
        results["sources"][source] = {
            "description": description,
            "images": images,
            "instances": counts,
            "map50": round(float(metrics.box.map50), 4),
            "map50_95": round(float(metrics.box.map), 4),
            "ap50_per_class": per_class,
        }
        print(f"{source}: {images} images, mAP50 {metrics.box.map50:.3f}, per class {per_class}", flush=True)
    results["seconds"] = round(time.perf_counter() - started, 1)
    with open(os.path.join(WORK, "results.json"), "w", encoding="utf-8") as fh:
        json.dump(results, fh, indent=2)
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
