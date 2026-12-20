# Person tracking

Stable track IDs are what turn per-frame detections into per-worker incidents. The rule engine deduplicates
violations by `(track, zone, violation)`, and video statistics count distinct track IDs. Every identity switch or
fragmented track can therefore show up as a duplicate incident or an inflated worker count.

## Algorithm (`backend/app/services/tracker_service.py`)

For each frame, separately for each class (a hard hat must never inherit a person's ID):

1. **Predict.** Each track's box is moved forward with a constant-velocity model. The velocity is an exponentially
   smoothed per-frame centre displacement (smoothing 0.5) and is extrapolated over the frames since the track was
   last matched.
2. **Associate.** Detections are assigned to predicted tracks by an optimal assignment (Hungarian algorithm via
   `scipy.optimize.linear_sum_assignment`, maximising total IoU). Pairs below IoU 0.3 are rejected.
3. **Low-confidence second stage (optional, off by default).** In the ByteTrack style, detections in a configured
   confidence band are matched to the still-unmatched tracks at IoU 0.5 or above, and never start a new track.
4. **Confirmation.** Unmatched detections start *tentative* tracks. A track is confirmed, and only then receives
   its public ID, after matching in 2 consecutive frames (`min_hits=2`); a tentative track is dropped the first frame
   it is missed. Detections of tentative tracks carry no ID, and the video and webcam pipelines raise incidents only
   for confirmed tracks, so a one-frame false positive never becomes a "worker" or an incident.
5. **Lifecycle.** Confirmed tracks unmatched for more than `max_tracking_age` frames (default 30, adjustable in
   Settings) are dropped.

The previous tracker matched detections one at a time, in the order the detector emitted them, against each track's
last box. `test_adjacent_workers_keep_their_ids_whatever_the_detector_order` reproduces the swap this caused (and
fails on the previous code). `test_moving_worker_is_reassociated_after_an_occlusion` covers the fragmentation that
the motion model prevents.

## Controlled comparison

`python scripts/tracker_benchmark.py` (from `backend/`) runs each variant on the same **synthetic** scenes and
writes `reports/tracker_benchmark.json`. The scenes are simulated rather than recorded so that every true identity
is known exactly. They contain:

- 4, 8 or 12 workers walking at 0.002 to 0.012 frame-widths per frame, turning at random and bouncing off the edges;
- occlusion bursts of 3 to 20 frames (70% fully hidden; otherwise detected at confidence 0.25 to 0.5);
- 3% random misses, box jitter of 0.004 in position and 3% in size, and on average 0.3 false positives per frame;
- detections emitted in descending confidence order, as YOLO does.

Each density has 20 scenes of 300 frames. Metrics: IDF1 (identity-level F1), MOTA, identity switches (CLEAR-MOT),
and distinct track IDs per worker. Ground truth is matched to tracked boxes at IoU 0.5 or above.

Results are means over the 20 scenes. FP is false-positive tracked boxes per scene. Tracks per worker counts every
distinct ID emitted (what the video summary reports as unique tracks), divided by the true number of workers.

| Workers | Variant | IDF1 | MOTA | ID switches | IDs per worker | Tracks per worker | FP |
|---------|---------|------|------|-------------|----------------|-------------------|----|
| 4 | previous (sequential, last box) | 0.524 | 0.812 | 14.0 | 3.94 | 13.74 | 46.5 |
| 4 | optimal matching, last box | 0.532 | 0.812 | 13.9 | 3.84 | 13.71 | 46.5 |
| 4 | greedy global matching + motion | 0.613 | 0.815 | 11.1 | 3.17 | 13.43 | 46.5 |
| 4 | optimal matching + motion | 0.613 | 0.815 | 10.9 | 3.14 | 13.43 | 46.5 |
| 4 | **+ confirmation, min_hits=2 (default)** | **0.658** | **0.848** | **7.4** | **2.67** | **2.54** | **0.3** |
| 4 | + confirmation, min_hits=3 | 0.657 | 0.839 | 7.0 | 2.60 | 2.44 | 0.2 |
| 4 | default + low-confidence stage (detector at 0.25) | 0.695 | 0.870 | 6.9 | 2.52 | 2.35 | 0.5 |
| 8 | previous | 0.536 | 0.832 | 31.8 | 4.34 | 8.21 | 45.5 |
| 8 | optimal matching, last box | 0.559 | 0.834 | 27.2 | 4.05 | 8.14 | 45.5 |
| 8 | greedy global matching + motion | 0.596 | 0.835 | 25.8 | 3.62 | 7.83 | 45.5 |
| 8 | optimal matching + motion | 0.596 | 0.835 | 24.1 | 3.50 | 7.83 | 45.5 |
| 8 | **default** | **0.637** | **0.847** | **19.7** | **3.14** | **2.50** | **0.8** |
| 8 | + confirmation, min_hits=3 | 0.636 | 0.838 | 18.8 | 3.06 | 2.43 | 0.7 |
| 8 | default + low-confidence stage | 0.681 | 0.873 | 16.1 | 2.71 | 2.12 | 0.8 |
| 12 | previous | 0.489 | 0.848 | 61.8 | 5.03 | 6.12 | 43.5 |
| 12 | optimal matching, last box | 0.516 | 0.852 | 47.8 | 4.43 | 6.07 | 43.5 |
| 12 | greedy global matching + motion | 0.564 | 0.852 | 47.8 | 4.05 | 5.87 | 43.5 |
| 12 | optimal matching + motion | 0.590 | 0.853 | 42.5 | 3.75 | 5.82 | 43.5 |
| 12 | **default** | **0.610** | **0.859** | **36.0** | **3.40** | **2.48** | **1.1** |
| 12 | + confirmation, min_hits=3 | 0.611 | 0.850 | 34.3 | 3.30 | 2.40 | 1.1 |
| 12 | default + low-confidence stage | 0.664 | 0.881 | 31.1 | 2.99 | 2.09 | 1.2 |

The scenes are seeded, so the benchmark is deterministic; two runs gave identical tables.

What this shows:

- **Compared with the previous tracker, the default raises IDF1 by 0.10 to 0.13.** It is better on 17 to 19 of the
  20 scenes at each density. It also cuts identity switches by 38 to 47% and removes 42 to 46 false-positive tracked
  boxes per scene (better on all 20 scenes at every density).
- **The motion model is the largest association gain.** It raises IDF1 by 0.04 to 0.08 over matching against the
  last box, because a moving worker who reappears after an occlusion is usually no longer overlapping their last box.
- **Optimal assignment matters when the scene is crowded.** It is identical to greedy global matching at 4 workers,
  but at 12 workers IDF1 is 0.590 against 0.564, with 42.5 against 47.8 identity switches.
- **Confirmation is what makes the worker count meaningful.** Without it, every false-positive detection starts a
  track, so the video summary reported 5.8 to 13.4 distinct tracks per real worker. With `min_hits=2` it is about
  2.5. The cost is one frame of delay before a new track gets its ID, which shows as 6 to 7% more misses (FN).
  `min_hits=3` removes slightly more identity switches but misses more and lowers MOTA, so the default is 2.
- **The low-confidence stage helps further** (IDF1 +0.04 to +0.05 on top of the default), but only if the detector
  emits boxes below the pipeline's confidence threshold of 0.5 (`MODEL_CONFIDENCE_THRESHOLD`). Lowering that
  threshold affects everything downstream, not just tracking, so the stage stays opt-in
  (`low_confidence_band=(0.25, 0.5)`) until it is evaluated on real footage.

## Limitations

- The scenes are synthetic. They measure the association logic under controlled conditions, not end-to-end
  performance on site footage. A labelled multi-object-tracking clip from the target cameras is needed before
  claiming real-world numbers.
- There is no appearance model (re-identification embeddings). Two workers who swap positions while both are hidden
  cannot be told apart. Identities still fragment after long occlusions: the default gives 2.7 to 3.4 IDs per worker
  in these deliberately hard scenes.
- A false positive that persists for two or more frames is still confirmed as a track. The synthetic false positives
  are independent from frame to frame. A real detector's false positives (a hard hat on a shelf, a reflective sign)
  can persist, and only a labelled clip from the target cameras can measure that.
