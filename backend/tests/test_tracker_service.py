import pytest

from app.schemas.detection import BoundingBox, DetectedObject
from app.services.tracker_service import TrackerService


def _det(x: float) -> DetectedObject:
    return DetectedObject(class_id=0, class_name="person", confidence=0.9, bbox=BoundingBox(x=x, y=0.1, w=0.1, h=0.2))


def test_new_detection_gets_track_id():
    tracker = TrackerService(camera_id="cam-1", min_hits=1)
    detections = [_det(0.1)]
    tracker.update(detections)
    assert detections[0].track_id is not None


def test_same_position_reuses_track_id():
    tracker = TrackerService(camera_id="cam-1", min_hits=1)
    first = [_det(0.1)]
    tracker.update(first)
    track_id_1 = first[0].track_id

    second = [_det(0.11)]  # nearly identical bbox -> should match via IoU
    tracker.update(second)
    assert second[0].track_id == track_id_1


def test_trajectory_grows_over_updates():
    tracker = TrackerService(camera_id="cam-1", min_hits=1)
    det = [_det(0.1)]
    tracker.update(det)
    tracker.update([_det(0.1)])
    trajectory = tracker.get_trajectory(det[0].track_id)
    assert len(trajectory) == 2


def _person(x: float, y: float = 0.4, conf: float = 0.9, cls: str = "person") -> DetectedObject:
    return DetectedObject(class_id=0, class_name=cls, confidence=conf, bbox=BoundingBox(x=x, y=y, w=0.1, h=0.2))


def test_adjacent_workers_keep_their_ids_whatever_the_detector_order():
    """Two workers stand side by side (A at x=0.30, B at x=0.36), then shift right. A's new box (0.335) overlaps
    B's track more (IoU 0.60) than A's own (0.48), and the detector lists it first. Matching one detection at a time
    hands B's ID to A and starts a new track for B (B's box overlaps A's track by only 0.18); the optimal assignment
    (0.48 + 0.82 > 0.60 + 0.18) keeps both IDs."""
    tracker = TrackerService(camera_id="cam-x", min_hits=1)
    a, b = _person(0.30), _person(0.36)
    tracker.update([a, b])
    tracker.update([_person(0.30), _person(0.36)])  # stationary: zero velocity
    a3, b3 = _person(0.335), _person(0.37)
    tracker.update([a3, b3])
    assert a3.track_id == a.track_id and b3.track_id == b.track_id


def test_moving_worker_is_reassociated_after_an_occlusion():
    tracker = TrackerService(camera_id="cam-occ", min_hits=1)
    first = _person(0.10)
    tracker.update([first])
    for step in range(1, 4):  # moving right 0.03 per frame
        tracker.update([_person(0.10 + 0.03 * step)])
    for _ in range(5):  # hidden for 5 frames
        tracker.update([])
    back = _person(0.10 + 0.03 * 9)  # 0.15 past the last seen box: IoU with that box is 0
    tracker.update([back])
    assert back.track_id == first.track_id


def test_without_motion_the_same_occlusion_fragments_the_track():
    tracker = TrackerService(camera_id="cam-occ2", min_hits=1, use_motion=False)
    first = _person(0.10)
    tracker.update([first])
    for step in range(1, 4):
        tracker.update([_person(0.10 + 0.03 * step)])
    for _ in range(5):
        tracker.update([])
    back = _person(0.10 + 0.03 * 9)
    tracker.update([back])
    assert back.track_id != first.track_id


def test_velocity_of_a_new_track_is_the_first_displacement():
    tracker = TrackerService(camera_id="cam-v", min_hits=1)
    det = _person(0.10)
    tracker.update([det])
    tracker.update([_person(0.12)])
    track = tracker._find(det.track_id)
    assert track.vx == pytest.approx(0.02) and track.age == 0


def test_assignment_does_not_depend_on_detection_order():
    def run(order):
        tracker = TrackerService(camera_id="cam-o", min_hits=1)
        dets = [_person(x) for x in (0.1, 0.3, 0.5)]
        tracker.update(dets)
        nxt = [_person(x) for x in (0.11, 0.31, 0.51)]
        tracker.update([nxt[i] for i in order])
        return [dets.index(next(d for d in dets if d.track_id == n.track_id)) for n in nxt]

    assert run([0, 1, 2]) == run([2, 0, 1]) == [0, 1, 2]


def test_classes_never_share_tracks():
    tracker = TrackerService(camera_id="cam-c", min_hits=1)
    person = _person(0.2)
    tracker.update([person])
    helmet = _person(0.2, cls="hardhat")
    tracker.update([helmet])
    assert helmet.track_id != person.track_id


def test_low_confidence_band_extends_tracks_but_never_starts_them():
    tracker = TrackerService(camera_id="cam-l", min_hits=1, low_confidence_band=(0.25, 0.5))
    lone = _person(0.7, conf=0.3)
    tracker.update([lone])
    assert lone.track_id is None and tracker.active_track_ids() == []
    strong = _person(0.2)
    tracker.update([strong])
    weak = _person(0.21, conf=0.3)  # partly occluded next frame
    tracker.update([weak])
    assert weak.track_id == strong.track_id


def test_tentative_track_gets_an_id_only_once_confirmed():
    tracker = TrackerService(camera_id="cam-t", min_hits=3)
    ids = [tracker.update([_person(0.30 + 0.01 * i)])[0].track_id for i in range(4)]
    assert ids[0] is None and ids[1] is None
    assert ids[2] is not None and ids[3] == ids[2]
    assert tracker.active_track_ids() == [ids[2]]


def test_one_frame_false_positive_never_receives_or_consumes_an_id():
    tracker = TrackerService(camera_id="cam-t", min_hits=2)
    first = [tracker.update([_person(0.1 + 0.01 * i)])[0].track_id for i in range(2)][-1]
    blip = tracker.update([_person(0.12), _person(0.8, y=0.7)])  # the blip at x=0.8 appears once
    assert blip[1].track_id is None
    tracker.update([_person(0.13)])  # the blip is missed: its tentative track is dropped
    assert tracker.active_track_ids() == [first]
    newcomer = [tracker.update([_person(0.14), _person(0.6, y=0.1)])[1].track_id for _ in range(2)][-1]
    assert int(newcomer.rsplit("-", 1)[1]) == int(first.rsplit("-", 1)[1]) + 1  # no ID was spent on the blip


def test_tentative_track_missed_once_is_dropped_but_confirmed_track_survives():
    tracker = TrackerService(camera_id="cam-t", min_hits=2, max_age=5)
    tracker.update([_person(0.5)])
    tracker.update([])
    assert tracker.update([_person(0.5)])[0].track_id is None  # restarted as a new tentative track
    confirmed = tracker.update([_person(0.5)])[0].track_id
    for _ in range(5):
        tracker.update([])
    assert tracker.update([_person(0.5)])[0].track_id == confirmed


def test_min_hits_must_be_positive():
    with pytest.raises(ValueError):
        TrackerService(camera_id="cam-t", min_hits=0)
