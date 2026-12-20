"""
Operator-adjustable settings that the running pipeline reads on every use.

The defaults come from the environment (MODEL_CONFIDENCE_THRESHOLD, MODEL_IOU_THRESHOLD); PUT /api/settings replaces
them for this process. They are held in memory, so a restart returns to the environment defaults; the change itself
is recorded in the audit log.

- confidence_threshold and iou_threshold are passed to every detector call (image, frame, video, stream).
- max_tracking_age is applied to trackers created after the change (each new video job or webcam session);
  a tracker already running keeps the value it was created with, so IDs within one session stay consistent.
"""

from threading import Lock

from app.core.config import settings as env_settings
from app.schemas.settings import DetectionSettings, SystemSettings

_lock = Lock()
_current: SystemSettings | None = None


def _defaults() -> SystemSettings:
    return SystemSettings(
        detection=DetectionSettings(
            confidence_threshold=env_settings.MODEL_CONFIDENCE_THRESHOLD,
            iou_threshold=env_settings.MODEL_IOU_THRESHOLD,
        )
    )


def get_settings() -> SystemSettings:
    global _current
    with _lock:
        if _current is None:
            _current = _defaults()
        return _current.model_copy(deep=True)


def set_settings(value: SystemSettings) -> SystemSettings:
    global _current
    with _lock:
        _current = value.model_copy(deep=True)
        return _current.model_copy(deep=True)


def reset() -> None:
    """Return to the environment defaults (used by tests)."""
    global _current
    with _lock:
        _current = None


def detection() -> DetectionSettings:
    return get_settings().detection
