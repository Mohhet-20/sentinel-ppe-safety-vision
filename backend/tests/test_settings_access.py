"""Settings are readable by any signed-in user, writable only by administrators and safety leads, and every field
is applied by the running pipeline (no display-only settings)."""

import uuid

import pytest

from app.services import runtime_settings
from app.services.inference_service import inference_service
from app.services.webcam_session_service import webcam_sessions


@pytest.fixture(autouse=True)
def _restore_settings():
    runtime_settings.reset()
    yield
    runtime_settings.reset()


def _token(client, username: str, password: str) -> dict:
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _user_with_role(client, admin: dict, role: str) -> dict:
    name = f"{role}-{uuid.uuid4().hex[:8]}"
    r = client.post(
        "/api/users/",
        json={"username": name, "email": f"{name}@example.com", "password": "Passw0rd!x", "role": role},
        headers=admin,
    )
    assert r.status_code == 200, r.text
    return _token(client, name, "Passw0rd!x")


def test_viewer_can_read_but_not_change_settings(client):
    admin = _token(client, "admin", "ChangeMe123!")
    viewer = _user_with_role(client, admin, "viewer")
    current = client.get("/api/settings", headers=viewer)
    assert current.status_code == 200
    changed = current.json()
    changed["detection"]["confidence_threshold"] = 0.05
    assert client.put("/api/settings", json=changed, headers=viewer).status_code == 403
    assert client.get("/api/settings", headers=admin).json()["detection"]["confidence_threshold"] != 0.05


def test_safety_lead_and_admin_can_change_settings(client):
    admin = _token(client, "admin", "ChangeMe123!")
    lead = _user_with_role(client, admin, "safety_lead")
    body = client.get("/api/settings", headers=lead).json()
    body["detection"]["max_tracking_age"] = 45
    assert client.put("/api/settings", json=body, headers=lead).status_code == 200
    body["detection"]["max_tracking_age"] = 30
    assert client.put("/api/settings", json=body, headers=admin).status_code == 200


def test_defaults_come_from_the_environment(client):
    from app.core.config import settings as env

    body = client.get("/api/settings", headers=_token(client, "admin", "ChangeMe123!")).json()
    assert body["detection"]["confidence_threshold"] == env.MODEL_CONFIDENCE_THRESHOLD
    assert body["detection"]["iou_threshold"] == env.MODEL_IOU_THRESHOLD


def test_thresholds_reach_the_detector(client, monkeypatch):
    admin = _token(client, "admin", "ChangeMe123!")
    body = client.get("/api/settings", headers=admin).json()
    body["detection"].update(confidence_threshold=0.27, iou_threshold=0.61)
    assert client.put("/api/settings", json=body, headers=admin).status_code == 200

    calls: list[dict] = []

    class FakeModel:
        def predict(self, source, **kwargs):
            calls.append(kwargs)
            return []

    monkeypatch.setattr(inference_service, "model", FakeModel())
    monkeypatch.setattr(inference_service, "is_loaded", True)
    inference_service.predict_frame(object())
    assert calls and calls[0]["conf"] == 0.27 and calls[0]["iou"] == 0.61


def test_tracking_age_applies_to_new_sessions_only(client):
    admin = _token(client, "admin", "ChangeMe123!")
    before = webcam_sessions.start("before")
    body = client.get("/api/settings", headers=admin).json()
    body["detection"]["max_tracking_age"] = 7
    assert client.put("/api/settings", json=body, headers=admin).status_code == 200
    after = webcam_sessions.start("after")
    assert after.tracker.max_age == 7
    assert before.tracker.max_age == 30
    webcam_sessions.stop(before.session_id)
    webcam_sessions.stop(after.session_id)


def test_change_is_audited_with_old_and_new_values(client):
    admin = _token(client, "admin", "ChangeMe123!")
    body = client.get("/api/settings", headers=admin).json()
    body["detection"]["confidence_threshold"] = 0.4
    client.put("/api/settings", json=body, headers=admin)
    logs = client.get("/api/audit?category=configuration", headers=admin).json()
    assert any("confidence 0.50 -> 0.40" in e["summary"] for e in logs)


def test_out_of_range_values_are_rejected(client):
    admin = _token(client, "admin", "ChangeMe123!")
    body = client.get("/api/settings", headers=admin).json()
    body["detection"]["confidence_threshold"] = 1.5
    assert client.put("/api/settings", json=body, headers=admin).status_code == 422
