"""Deleting a report must not leave its share links behind.

Production runs PostgreSQL, which enforces every foreign key; local SQLite
ignores them unless ``PRAGMA foreign_keys=ON`` is issued. The rest of the suite
depends on that leniency in its fixtures, so this module opts in locally: it is
the only place where the real constraint behaviour is exercised, which is what
made the original bug invisible in CI.
"""

from __future__ import annotations

from sqlalchemy import event, select
from sqlalchemy.orm import Session

from fastapi.testclient import TestClient

from app.core.security import hash_password
from app.db.seed import seed
from app.db.session import SessionLocal, engine
from app.main import app
from app.models import Organization, Report, ReportShareLink, Role, User

ADMIN_EMAIL = "admin@convocaradar.io"
PASSWORD = "ConvocaRadarLocal123!"
ORG_SLUG = "convocaradar-local"


@event.listens_for(engine, "connect")
def _enforce_sqlite_foreign_keys(dbapi_connection, _connection_record) -> None:
    dbapi_connection.execute("PRAGMA foreign_keys=ON")


# Drop any connection opened before the listener above was registered.
engine.dispose()


def _seed_admin() -> None:
    seed()
    db: Session = SessionLocal()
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


def _client_and_token() -> tuple[TestClient, dict[str, str]]:
    _seed_admin()
    client = TestClient(app)
    login = client.post("/api/v1/auth/login", json={"email": ADMIN_EMAIL, "password": PASSWORD})
    assert login.status_code == 200
    # _extract_token prefers the cookie over the Authorization header, which
    # would also drag every state-changing request through verify_csrf.
    client.cookies.clear()
    return client, {"Authorization": f"Bearer {login.json()['access_token']}"}


def test_delete_report_removes_its_share_links() -> None:
    """A shared report can be deleted, and its public URL stops resolving.

    ``report_share_links.report_id`` is a plain foreign key with no ON DELETE
    CASCADE. Deleting the parent first therefore raised an IntegrityError and
    the API answered 500 "Internal server error" -- the reported symptom, since
    the reports page exposes a "Compartir" panel and faculty bulletins create a
    link implicitly.
    """
    client, auth = _client_and_token()
    created = client.post(
        "/api/v1/reports", headers=auth, json={"title": "Reporte compartido", "format": "html"}
    )
    assert created.status_code == 200
    report_id = created.json()["id"]
    link = client.post(f"/api/v1/reports/{report_id}/share-links", headers=auth, json={})
    assert link.status_code == 201
    share_token = link.json()["token"]
    assert client.get(f"/api/v1/public/reports/{share_token}").status_code == 200

    deleted = client.delete(f"/api/v1/reports/{report_id}", headers=auth)
    assert deleted.status_code == 204

    db = SessionLocal()
    try:
        assert db.scalar(select(Report).where(Report.id == report_id)) is None
        assert (
            db.scalar(select(ReportShareLink).where(ReportShareLink.report_id == report_id)) is None
        )
    finally:
        db.close()

    assert client.get(f"/api/v1/public/reports/{share_token}").status_code == 404


def test_delete_report_without_share_links_still_succeeds() -> None:
    """The unshared path keeps working: 204, row gone, nothing left behind."""
    client, auth = _client_and_token()
    created = client.post(
        "/api/v1/reports", headers=auth, json={"title": "Reporte sin compartir", "format": "html"}
    )
    assert created.status_code == 200
    report_id = created.json()["id"]

    deleted = client.delete(f"/api/v1/reports/{report_id}", headers=auth)
    assert deleted.status_code == 204

    db = SessionLocal()
    try:
        assert db.scalar(select(Report).where(Report.id == report_id)) is None
    finally:
        db.close()
