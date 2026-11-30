"""Downloading a report twice must not regenerate it twice.

Regenerating a full-catalogue PDF costs ~46 s (24 s of HTML plus ~22 s of
Playwright rendering). The download endpoint stored the artifact on every call
but ignored it on the next one, so every download paid the full cost and any
request slower than the proxy timeout died with "socket hang up".
"""

from __future__ import annotations

from sqlalchemy import select

from fastapi.testclient import TestClient

from app.api.v1 import reports as reports_module
from app.core.security import hash_password
from app.db.seed import seed
from app.db.session import SessionLocal
from app.main import app
from app.models import Organization, Role, User

ADMIN_EMAIL = "admin@convocaradar.io"
PASSWORD = "ConvocaRadarLocal123!"
ORG_SLUG = "convocaradar-local"


def _client_and_token() -> tuple[TestClient, dict[str, str]]:
    seed()
    db = SessionLocal()
    try:
        org = db.scalar(select(Organization).where(Organization.slug == ORG_SLUG))
        assert org is not None
        if not db.scalar(select(User).where(User.email == ADMIN_EMAIL)):
            db.add(
                User(
                    email=ADMIN_EMAIL,
                    name="Admin User",
                    password_hash=hash_password(PASSWORD),
                    role=Role.admin.value,
                    organization_id=org.id,
                )
            )
            db.commit()
    finally:
        db.close()

    client = TestClient(app)
    login = client.post("/api/v1/auth/login", json={"email": ADMIN_EMAIL, "password": PASSWORD})
    assert login.status_code == 200
    client.cookies.clear()
    return client, {"Authorization": f"Bearer {login.json()['access_token']}"}


def test_second_download_serves_the_stored_artifact(monkeypatch) -> None:
    client, auth = _client_and_token()
    created = client.post(
        "/api/v1/reports", headers=auth, json={"title": "Reuso de artefacto", "format": "csv"}
    )
    assert created.status_code == 200
    report_id = created.json()["id"]

    calls = {"n": 0}
    real_export = reports_module.export_csv

    def counting_export(opportunities):
        calls["n"] += 1
        return real_export(opportunities)

    monkeypatch.setattr(reports_module, "export_csv", counting_export)

    first = client.get(f"/api/v1/reports/{report_id}/download", headers=auth)
    assert first.status_code == 200
    assert calls["n"] == 1, "the first download must generate the artifact"

    second = client.get(f"/api/v1/reports/{report_id}/download", headers=auth)
    assert second.status_code == 200
    assert calls["n"] == 1, "the second download must serve the stored artifact"
    assert second.content == first.content


def test_download_after_regenerate_builds_a_fresh_artifact(monkeypatch) -> None:
    """Regenerating clears file_path, so the next download must rebuild it."""
    client, auth = _client_and_token()
    created = client.post(
        "/api/v1/reports", headers=auth, json={"title": "Reuso tras regenerar", "format": "csv"}
    )
    assert created.status_code == 200
    report_id = created.json()["id"]

    calls = {"n": 0}
    real_export = reports_module.export_csv

    def counting_export(opportunities):
        calls["n"] += 1
        return real_export(opportunities)

    monkeypatch.setattr(reports_module, "export_csv", counting_export)

    assert client.get(f"/api/v1/reports/{report_id}/download", headers=auth).status_code == 200
    assert calls["n"] == 1

    regenerated = client.post(f"/api/v1/reports/{report_id}/regenerate", headers=auth)
    assert regenerated.status_code == 200
    assert regenerated.json()["file_path"] is None

    assert client.get(f"/api/v1/reports/{report_id}/download", headers=auth).status_code == 200
    assert calls["n"] == 2, "a regenerated report must be exported again"
