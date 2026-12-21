"""Regression tests for critical and high audit remediations."""

from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ.setdefault("DATABASE_URL", "sqlite:///./test_convocaradar.db")

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.frontend import password_reset_url
from app.core.security import create_access_token, hash_password
from app.db.seed import seed
from app.db.session import SessionLocal
from app.main import app
from app.models import Faculty, FacultyProfile, Organization, Role, Source, User
from app.services.validation import fetch_public_http_url, hostname_resolves_to_private_address


def _seed_users() -> tuple[str, str, str]:
    seed()
    db = SessionLocal()
    try:
        org = db.scalar(select(Organization).where(Organization.slug == "convocaradar-local"))
        assert org is not None
        admin = db.scalar(select(User).where(User.email == "admin@convocaradar.io"))
        if admin is None:
            admin = User(
                email="admin@convocaradar.io",
                name="Admin",
                password_hash=hash_password("ConvocaRadarLocal123!"),
                role=Role.admin.value,
                organization_id=org.id,
            )
            db.add(admin)
        researcher = db.scalar(select(User).where(User.email == "researcher@convocaradar.io"))
        if researcher is None:
            researcher = User(
                email="researcher@convocaradar.io",
                name="Researcher",
                password_hash=hash_password("ConvocaRadarLocal123!"),
                role=Role.researcher.value,
                organization_id=org.id,
            )
            db.add(researcher)
        db.commit()
        return org.id, str(admin.id), str(researcher.id)
    finally:
        db.close()


def _client(user_id: str) -> TestClient:
    token = create_access_token(user_id, extra={"scope": "access", "password_changed_at": 0})
    client = TestClient(app)
    client.headers["Authorization"] = f"Bearer {token}"
    return client


def test_password_reset_url_includes_observatorio_base_path() -> None:
    assert (
        password_reset_url("abc", "http://localhost:3002")
        == "http://localhost:3002/observatorio/reset-password?token=abc"
    )
    assert (
        password_reset_url("abc", "https://app.example.edu/observatorio")
        == "https://app.example.edu/observatorio/reset-password?token=abc"
    )


def test_rescore_all_requires_admin() -> None:
    _, _, researcher_id = _seed_users()
    response = _client(researcher_id).post("/api/v1/admin/opportunities/rescore-all")
    assert response.status_code == 403


def test_run_all_and_reanalyze_all_require_manager_or_admin() -> None:
    _, _, researcher_id = _seed_users()
    client = _client(researcher_id)
    run_all = client.post("/api/v1/sources/run-all")
    reanalyze = client.post("/api/v1/opportunities/reanalyze-all")
    assert run_all.status_code == 403
    assert reanalyze.status_code == 403


def test_reset_dom_hash_does_not_touch_another_org_source() -> None:
    org_id, admin_id, _ = _seed_users()
    db = SessionLocal()
    try:
        other = Organization(
            name="Otra Org Hash",
            slug="otra-org-hash",
            type="university",
            country="Colombia",
        )
        db.add(other)
        db.flush()
        foreign = Source(
            organization_id=other.id,
            name="Fuente ajena",
            key="foreign-reset-hash",
            base_url="https://example.edu/calls",
            source_type="html",
            enabled=True,
            dom_hash="keep-me",
            selector_failures=4,
        )
        owned = db.scalar(select(Source).where(Source.key == "minciencias"))
        assert owned is not None
        owned.organization_id = org_id
        owned.dom_hash = "owned-hash"
        owned.selector_failures = 2
        db.add(foreign)
        db.commit()
        foreign_id = foreign.id
        owned_id = owned.id
    finally:
        db.close()

    response = _client(admin_id).post("/api/v1/admin/sources/reset-dom-hash", params={"all": "true"})
    assert response.status_code == 200

    db = SessionLocal()
    try:
        foreign_after = db.get(Source, foreign_id)
        owned_after = db.get(Source, owned_id)
        assert foreign_after is not None
        assert owned_after is not None
        assert foreign_after.dom_hash == "keep-me"
        assert foreign_after.selector_failures == 4
        assert owned_after.dom_hash is None
        assert owned_after.selector_failures == 0
    finally:
        db.close()


def test_faculty_profile_update_rejects_other_organization() -> None:
    org_id, admin_id, _ = _seed_users()
    db = SessionLocal()
    try:
        other = Organization(
            name="Otra Org Facultad",
            slug="otra-org-facultad",
            type="university",
            country="Colombia",
        )
        db.add(other)
        db.flush()
        faculty = Faculty(
            organization_id=other.id,
            key="FX",
            name="Facultad Ajena",
            slug="facultad-ajena",
        )
        db.add(faculty)
        db.flush()
        from app.models import InstitutionalAxis

        axis = InstitutionalAxis(
            organization_id=other.id,
            key="ajeno",
            label="Eje ajeno",
        )
        db.add(axis)
        db.flush()
        profile = FacultyProfile(
            organization_id=other.id,
            faculty_id=faculty.id,
            axis_id=axis.id,
            description="Perfil de otra organización",
        )
        db.add(profile)
        db.commit()
        profile_id = profile.id
        local_faculty = db.scalar(select(Faculty).where(Faculty.organization_id == org_id))
        assert local_faculty is not None
    finally:
        db.close()

    listed = _client(admin_id).get("/api/v1/faculties")
    assert listed.status_code == 200
    keys = {item["key"] for item in listed.json()["faculties"]}
    assert "FX" not in keys

    updated = _client(admin_id).put(
        f"/api/v1/faculty-profiles/{profile_id}",
        json={"threshold": 0.5},
    )
    assert updated.status_code == 404


def test_hostname_resolving_to_private_address_is_rejected() -> None:
    with patch(
        "app.services.validation.socket.getaddrinfo",
        return_value=[(0, 0, 0, "", ("127.0.0.1", 0))],
    ):
        assert hostname_resolves_to_private_address("public-looking.example") is True


def test_fetch_public_http_url_rejects_redirect_to_private_destination() -> None:
    redirect = SimpleNamespace(
        is_redirect=True,
        headers={"location": "http://127.0.0.1/secret"},
        status_code=302,
    )
    client = SimpleNamespace(get=AsyncMock(return_value=redirect))

    async def _run() -> None:
        with patch(
            "app.services.validation.is_safe_public_fetch_url",
            side_effect=lambda url: not str(url).startswith("http://127.0.0.1"),
        ):
            try:
                await fetch_public_http_url(client, "https://example.com/call")
            except ValueError as exc:
                assert "safe public" in str(exc)
            else:
                raise AssertionError("redirect to a private destination must fail")

    import asyncio

    asyncio.run(_run())
