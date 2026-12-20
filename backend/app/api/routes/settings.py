"""
System settings endpoints. Values are applied by the running pipeline (see app.services.runtime_settings) and held
in memory, so a restart returns to the environment defaults. Mutations are written to the audit trail.
"""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.auth.dependencies import get_current_user, require_roles
from app.database.session import get_db
from app.models.user import User, UserRole
from app.schemas.settings import SystemSettings
from app.services import audit_service, runtime_settings

router = APIRouter(prefix="/settings", tags=["Settings"])


@router.get("", response_model=SystemSettings)
def get_settings(_user: User = Depends(get_current_user)) -> SystemSettings:
    return runtime_settings.get_settings()


@router.put("", response_model=SystemSettings)
def update_settings(
    payload: SystemSettings,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(UserRole.ADMIN, UserRole.SAFETY_LEAD)),
) -> SystemSettings:
    """Only administrators and safety leads may change system-wide settings; any signed-in user may read them."""
    previous = runtime_settings.detection()
    stored = runtime_settings.set_settings(payload)
    d = stored.detection
    audit_service.record(
        db,
        action="settings.update",
        actor=user.username,
        actor_id=user.id,
        target_type="settings",
        summary=(
            f"Detection settings: confidence {previous.confidence_threshold:.2f} -> {d.confidence_threshold:.2f}, "
            f"NMS IoU {previous.iou_threshold:.2f} -> {d.iou_threshold:.2f}, "
            f"max tracking age {previous.max_tracking_age} -> {d.max_tracking_age}"
        ),
    )
    return stored
