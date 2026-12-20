from pydantic import BaseModel, Field


class DetectionSettings(BaseModel):
    """Operator-tunable detection settings. Each field is read by the running pipeline (see
    app.services.runtime_settings); none of them is display-only."""

    confidence_threshold: float = Field(0.5, ge=0, le=1, description="Minimum detector confidence for a box.")
    iou_threshold: float = Field(0.45, ge=0, le=1, description="IoU used by the detector's non-maximum suppression.")
    max_tracking_age: int = Field(
        30, ge=1, le=600, description="Frames a track survives without a matching detection before it expires."
    )


class SystemSettings(BaseModel):
    detection: DetectionSettings = DetectionSettings()
