"""Admin endpoint: reset the listing fingerprint after a connector deploy."""

from __future__ import annotations

import os

os.environ.setdefault("DATABASE_URL", "sqlite:///./test_convocaradar.db")

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.security import create_access_token, hash_password
from app.db.seed import seed
from app.db.session import SessionLocal
from app.main import app
from app.models import Organization, Role, Source, User


def _client_with_admin() -> TestClient:
    seed()
    db = SessionLocal()
    try:
        org = db.scalar(
            select(Organization).where(Organization.slug == "convocaradar-local")
        )
        assert org is not None
        if not db.scalar(select(User).where(User.email == "admin@convocaradar.io")):
            db.add(
                User(
                    email="admin@convocaradar.io",
                    name="Admin",
                    password_hash=hash_password("ConvocaRadarLocal123!"),
                    role=Role.admin.value,
                    organization_id=org.id,
                )
            )
            db.commit()
        admin = db.scalar(select(User).where(User.email == "admin@convocaradar.io"))
        admin_id = str(admin.id)
        for source in db.scalars(select(Source).where(Source.organization_id.is_(None))):
            source.organization_id = org.id
        db.commit()
    finally:
        db.close()
    token = create_access_token(admin_id, extra={"scope": "access", "password_changed_at": 0})
    client = TestClient(app)
    client.headers["Authorization"] = f"Bearer {token}"
    return client


def _set_fingerprint(key: str, dom_hash: str, failures: int) -> None:
    db = SessionLocal()
    try:
        source = db.scalar(select(Source).where(Source.key == key))
        assert source is not None
        source.dom_hash = dom_hash
        source.selector_failures = failures
        db.commit()
    finally:
        db.close()


def _fingerprint(key: str) -> tuple[str | None, int]:
    db = SessionLocal()
    try:
        source = db.scalar(select(Source).where(Source.key == key))
        assert source is not None
        return source.dom_hash, source.selector_failures or 0
    finally:
        db.close()


def test_reset_requires_a_scope() -> None:
    client = _client_with_admin()
    response = client.post("/api/v1/admin/sources/reset-dom-hash")
    assert response.status_code == 400


def test_reset_targets_only_requested_keys() -> None:
    client = _client_with_admin()
    _set_fingerprint("anii-uruguay", "hash-anii", 3)
    _set_fingerprint("minciencias", "hash-minciencias", 2)

    response = client.post(
        "/api/v1/admin/sources/reset-dom-hash",
        params=[("source_key", "anii-uruguay")],
    )

    assert response.status_code == 200
    body = response.json()
    assert body["reset"] == 1
    assert body["keys"] == ["anii-uruguay"]
    assert _fingerprint("anii-uruguay") == (None, 0)
    assert _fingerprint("minciencias") == ("hash-minciencias", 2)


def test_reset_all_covers_every_fingerprinted_source() -> None:
    client = _client_with_admin()
    _set_fingerprint("anii-uruguay", "hash-anii", 1)
    _set_fingerprint("minciencias", "hash-minciencias", 1)

    response = client.post("/api/v1/admin/sources/reset-dom-hash", params={"all": "true"})

    assert response.status_code == 200
    assert response.json()["reset"] >= 2
    assert _fingerprint("anii-uruguay") == (None, 0)
    assert _fingerprint("minciencias") == (None, 0)
