# Detector evaluation on this project's own data

The detector is a pretrained YOLOv8n checkpoint ([`Hansung-Cho/yolov8-ppe-detection`](https://huggingface.co/Hansung-Cho/yolov8-ppe-detection),
`backend/models/best.pt`, identical to `ml/pretrained/hansung_cho_best.pt` by SHA-256). Its publisher reports
mAP@0.50 = 0.744 on their own validation split. `ml/scripts/11_evaluate_served_model.py` measures the same file on
the held-out **test** split of the merged dataset built in `ml/scripts`, separately for each source, because the
sources answer different questions:

| Source | Test images | What it can measure | mAP@0.50 | mAP@0.50:0.95 |
|---|---|---|---|---|
| ds3: Construction Site Safety | 279 | all 10 model classes, including the NO-* violation classes | **0.775** | 0.535 |
| ds1: independent | 833 | person, hard hat, vest, medical mask | **0.451** | 0.250 |
| ds2: independent (Roboflow ppe-6-classes) | 1,699 | person, hard hat, vest | **0.312** | 0.157 |

AP@0.50 per class:

| Class | ds3 | ds1 | ds2 |
|---|---|---|---|
| Person | 0.871 | 0.660 | 0.176 |
| Hardhat | 0.798 | 0.338 | 0.451 |
| Safety Vest | 0.807 | 0.363 | 0.308 |
| Mask | 0.921 | 0.444 | |
| NO-Hardhat | 0.707 | | |
| NO-Safety Vest | 0.795 | | |
| NO-Mask | 0.635 | | |
| Safety Cone | 0.532 | | |
| machinery | 0.946 | | |
| vehicle | 0.738 | | |

## How to read this

- **ds3 is an upper bound.** It uses exactly the model's taxonomy, and the checkpoint was very likely trained on
  this dataset, so some of these test images may have been training images. Its 0.775 agrees with the published
  0.744 and says little about new sites.
- **On sources the model has not seen, accuracy roughly halves.** ds1 and ds2 give mAP@0.50 of 0.45 and 0.31 for
  person, hard hat and vest. These are the numbers to expect on a new site before any fine-tuning.
- **ds2's person AP (0.18) is partly a labelling artifact.** ds2 annotates 768 people against 1,466 hard hats,
  so many visible people are unlabelled and correct person detections count as false positives. Its hard hat and
  vest APs are more trustworthy.
- **The violation classes (NO-Hardhat, NO-Safety Vest, NO-Mask) can only be measured on ds3.** Neither independent
  source labels violations, so there is no out-of-domain measurement of the classes that raise incidents.
- Classes the model does not have (gloves, boots, goggles) are excluded; see the limitations in the README.

## Reproduce

From the repository root, with the backend virtual environment and the merged dataset in `ml/dataset`:

```
backend/.venv/Scripts/python ml/scripts/11_evaluate_served_model.py
```

It writes `ml/runs/served_model_eval/results.json` (ignored by git). Settings: 640 px, conf 0.001, NMS IoU 0.6
(Ultralytics validation defaults), CPU. The run took 17 minutes on a laptop CPU.
