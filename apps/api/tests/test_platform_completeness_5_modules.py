"""Tests for the 5 platform-completeness modules (notifications, admin members, 2-level endorsements, LLM copilot/curation, network import)."""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy import select

from app.core.config import get_settings
from app.core.security import hash_password
from app.db.seed import seed
from app.db.session import SessionLocal
from app.main import app
from app.models import (
    Alert,
    Faculty,
    InstitutionalAxis,
    Opportunity,
    OpportunityAxisMatch,
    OpportunityStatus,
    Organization,
    ReportShareLink,
    Role,
    User,
)
from app.services import slugify
from app.services.alerts import dispatch_pending_alerts, run_weekly_faculty_bulletins

ADMIN_EMAIL = "admin@convocaradar.io"
MANAGER_EMAIL = "manager@convocaradar.io"
RESEARCHER_EMAIL = "researcher@convocaradar.io"
PASSWORD = "ConvocaRadarLocal123!"
ORG_SLUG = "convocaradar-local"


@pytest.fixture()
def ctx():
    seed()
    db = SessionLocal()
    try:
        org = db.scalar(select(Organization).where(Organization.slug == ORG_SLUG))
        assert org is not None
        for email, name, role in (
            (ADMIN_EMAIL, "Admin User", Role.admin.value),
            (MANAGER_EMAIL, "Manager Decano", Role.manager.value),
            (RESEARCHER_EMAIL, "Researcher User", Role.researcher.value),
        ):
            user = db.scalar(select(User).where(User.email == email))
            if not user:
                db.add(
                    User(
                        email=email,
                        name=name,
                        password_hash=hash_password(PASSWORD),
                        role=role,
                        organization_id=org.id,
                    )
                )
        db.commit()
        org_id = org.id
    finally:
        db.close()

    client = TestClient(app)

    def _login(email: str) -> dict[str, str]:
        resp = client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
        assert resp.status_code == 200
        return {
            "Authorization": f"Bearer {resp.json()['access_token']}",
            "X-CSRF-Protection": "1",
        }

    # _extract_token prefers the cookie over the Authorization header, and each
    # _login call above overwrites the shared client cookie. Clear it so every
    # request authenticates with its own Bearer token.
    ctx = SimpleNamespace(
        client=client,
        adm=_login(ADMIN_EMAIL),
        mgr=_login(MANAGER_EMAIL),
        res=_login(RESEARCHER_EMAIL),
        org_id=org_id,
    )
    client.cookies.clear()
    return ctx


def _create_opp(db, org_id: str, *, title: str) -> Opportunity:
    opp = Opportunity(
        organization_id=org_id,
        title=title,
        slug=slugify(title),
        entity="MinCiencias",
        country="Colombia",
        categories=["investigación"],
        topics=["tecnologia", "salud"],
        description="Convocatoria de investigación aplicada para universidades colombianas.",
        summary="Financiación de proyectos de I+D+i en salud y bioeconomía.",
        evaluation_criteria=[
            "Pertinencia científica y territorial (50%)",
            "Capacidad institucional y equipo (50%)",
        ],
        close_date=datetime.now(UTC).replace(tzinfo=None) + timedelta(days=25),
        status=OpportunityStatus.open.value,
        funding_amount_value=150000000.0,
        funding_amount_currency="COP",
        funding_amount_raw="COP 150.000.000",
        confidence_score=0.9,
    )
    db.add(opp)
    db.commit()
    db.refresh(opp)
    return opp


def test_module_a_mentions_notifications_autodispatch_and_weekly_bulletins(ctx):
    db = SessionLocal()
    try:
        opp = _create_opp(db, ctx.org_id, title="Convocatoria Menciones y Alertas")
        opp_id = opp.id
    finally:
        db.close()

    # Note with @researcher mention emits Alert for researcher
    note_res = ctx.client.post(
        f"/api/v1/opportunities/{opp_id}/notes",
        headers=ctx.adm,
        json={"content": "Por favor revisar requisitos financieros @researcher"},
    )
    assert note_res.status_code == 200, note_res.text
    assert "researcher" in note_res.json()["mentions"]

    notif_res = ctx.client.get("/api/v1/notifications", headers=ctx.res)
    assert notif_res.status_code == 200
    feed = notif_res.json()
    mention_items = [
        it
        for it in feed["items"]
        if it["alert_type"] == "mention" and it["opportunity_id"] == opp_id
    ]
    assert len(mention_items) >= 1
    alert_id = mention_items[0]["id"]

    # When no SMTP/Resend configured, dispatch_pending_alerts skips without failing
    db = SessionLocal()
    try:
        with patch.dict("os.environ", {"RESEND_API_KEY": "", "SMTP_HOST": ""}):
            get_settings.cache_clear()
            try:
                skip_stats = dispatch_pending_alerts(db, ctx.org_id, limit=25)
                assert skip_stats["skipped"] >= 1
                assert skip_stats["failed"] == 0
            finally:
                get_settings.cache_clear()
    finally:
        db.close()

    # Mark notification read
    read_res = ctx.client.post(f"/api/v1/notifications/{alert_id}/read", headers=ctx.res)
    assert read_res.status_code == 200
    assert read_res.json()["ok"] is True

    # Auto-dispatch when email transport configured (mocked dispatch_alert)
    db = SessionLocal()
    try:
        db.add(
            Alert(
                organization_id=ctx.org_id,
                opportunity_id=opp_id,
                alert_type="closing_soon",
                channel="email",
                recipient=ADMIN_EMAIL,
                subject="Auto dispatch check",
                message="Cierra pronto",
                status="pending",
            )
        )
        db.commit()
        with patch.dict("os.environ", {"RESEND_API_KEY": "re_test_123"}):
            get_settings.cache_clear()
            try:
                with patch("app.services.notifications.dispatch_alert") as m_disp:
                    m_disp.return_value = SimpleNamespace(
                        channel="email", status="sent", detail="ok"
                    )
                    sent_stats = dispatch_pending_alerts(db, ctx.org_id, limit=25)
                    assert sent_stats["sent"] >= 1
                    db.commit()
            finally:
                get_settings.cache_clear()

        # Weekly faculty bulletins idempotency check.
        # S1/S4: sólo un match confirmado alimenta el boletín semanal. El test
        # confirma el suyo en lugar de depender de una fila que otra suite dejó
        # atrás en la base compartida.
        faculty = db.scalar(select(Faculty).order_by(Faculty.key.asc()))
        axis = db.scalar(select(InstitutionalAxis).order_by(InstitutionalAxis.key.asc()))
        assert faculty is not None and axis is not None
        db.add(
            OpportunityAxisMatch(
                organization_id=ctx.org_id,
                opportunity_id=opp_id,
                faculty_id=faculty.id,
                axis_id=axis.id,
                embedding_score=0.6,
                final_score=0.8,
                reasons=["weekly bulletin test"],
                status="confirmed",
            )
        )
        db.commit()

        created_bulletins = run_weekly_faculty_bulletins(db, ctx.org_id, limit=5)
        assert len(created_bulletins) >= 1
        token = created_bulletins[0]["token"]
        assert db.scalar(select(ReportShareLink).where(ReportShareLink.token == token)) is not None
        db.commit()

        # Running immediately again skips because < 6 days old
        second_run = run_weekly_faculty_bulletins(db, ctx.org_id, limit=5)
        assert len(second_run) == 0
    finally:
        db.close()


def test_module_b_admin_member_invite_reset_delete_and_rbac(ctx):
    # Researcher cannot invite members
    forbidden = ctx.client.post(
        "/api/v1/organizations/current/members",
        headers=ctx.res,
        json={"email": "no@colmayor.edu.co", "name": "No", "role": "researcher"},
    )
    assert forbidden.status_code == 403

    # Admin creates new researcher
    inv = ctx.client.post(
        "/api/v1/organizations/current/members",
        headers=ctx.adm,
        json={
            "email": "docente.nuevo@colmayor.edu.co",
            "name": "Docente Nuevo",
            "role": "researcher",
        },
    )
    assert inv.status_code == 201, inv.text
    inv_data = inv.json()
    new_id = inv_data["member"]["id"]
    assert inv_data["temp_password"] is not None
    assert "/reset?token=" in inv_data["reset_url"]

    # Duplicate email returns 409
    dup = ctx.client.post(
        "/api/v1/organizations/current/members",
        headers=ctx.adm,
        json={"email": "docente.nuevo@colmayor.edu.co", "name": "Otro", "role": "researcher"},
    )
    assert dup.status_code == 409

    # Generate reset link
    rst = ctx.client.post(
        f"/api/v1/organizations/current/members/{new_id}/reset-link", headers=ctx.adm
    )
    assert rst.status_code == 200
    assert "/reset?token=" in rst.json()["reset_url"]

    # Delete created member succeeds
    dl = ctx.client.delete(f"/api/v1/organizations/current/members/{new_id}", headers=ctx.adm)
    assert dl.status_code == 204


def test_module_c_two_level_endorsement_and_letter_pdf_docx(ctx):
    db = SessionLocal()
    try:
        opp = _create_opp(db, ctx.org_id, title="Convocatoria Aval 2 Niveles")
        fac = db.scalar(select(Faculty))
        opp_id = opp.id
        fac_id = fac.id if fac else None
    finally:
        db.close()

    cr = ctx.client.post(
        f"/api/v1/opportunities/{opp_id}/endorsements",
        headers=ctx.res,
        json={
            "project_title": "Biomarcadores Clínicos Antioquia",
            "research_group": "GIBIO",
            "faculty_id": fac_id,
            "requested_amount": 90000000,
        },
    )
    assert cr.status_code == 200, cr.text
    req_id = cr.json()["id"]

    # Before approval letter download is 400
    pre_pdf = ctx.client.get(f"/api/v1/endorsements/{req_id}/letter?format=pdf", headers=ctx.res)
    assert pre_pdf.status_code == 400

    # Manager cannot grant final institutional 'approved' directly -> 403
    mgr_final = ctx.client.patch(
        f"/api/v1/endorsements/{req_id}",
        headers=ctx.mgr,
        json={"status": "approved", "reviewer_notes": "Intento directo"},
    )
    assert mgr_final.status_code == 403

    # Level 1: Manager grants faculty_approved -> 200
    lvl1 = ctx.client.patch(
        f"/api/v1/endorsements/{req_id}",
        headers=ctx.mgr,
        json={"status": "faculty_approved", "reviewer_notes": "Aval de decanatura aprobado"},
    )
    assert lvl1.status_code == 200
    assert lvl1.json()["status"] == "faculty_approved"

    # Level 2: Admin grants final approved -> 200 & triggers requester Alert
    lvl2 = ctx.client.patch(
        f"/api/v1/endorsements/{req_id}",
        headers=ctx.adm,
        json={"status": "approved", "reviewer_notes": "Aval institucional definitivo"},
    )
    assert lvl2.status_code == 200
    assert lvl2.json()["status"] == "approved"

    # PDF and DOCX official letters
    pdf_res = ctx.client.get(f"/api/v1/endorsements/{req_id}/letter?format=pdf", headers=ctx.res)
    assert pdf_res.status_code == 200
    assert pdf_res.content[:4] == b"%PDF"

    docx_res = ctx.client.get(f"/api/v1/endorsements/{req_id}/letter?format=docx", headers=ctx.res)
    assert docx_res.status_code == 200
    assert docx_res.content[:2] == b"PK"
    with zipfile.ZipFile(io.BytesIO(docx_res.content)) as zf:
        assert "word/document.xml" in zf.namelist()
        xml_txt = zf.read("word/document.xml").decode("utf-8")
        assert "Biomarcadores" in xml_txt


def test_module_d_llm_proposal_copilot_docx_and_curator_edit(ctx):
    db = SessionLocal()
    try:
        opp = _create_opp(db, ctx.org_id, title="Convocatoria Copiloto LLM y Curación")
        opp_id = opp.id
    finally:
        db.close()

    # Researcher cannot edit curator fields -> 403
    res_patch = ctx.client.patch(
        f"/api/v1/opportunities/{opp_id}",
        headers=ctx.res,
        json={"title": "Intento cambio no autorizado"},
    )
    assert res_patch.status_code == 403

    # Admin can curate fields -> 200
    adm_patch = ctx.client.patch(
        f"/api/v1/opportunities/{opp_id}",
        headers=ctx.adm,
        json={"funding_amount_raw": "COP 300.000.000", "funding_amount_value": 300000000.0},
    )
    assert adm_patch.status_code == 200
    assert adm_patch.json()["funding_amount_value"] == 300000000.0

    # Mock LLM completion for proposal draft + .docx export
    class FakeLlmClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, *args, **kwargs):
            return SimpleNamespace(
                status_code=200,
                raise_for_status=lambda: None,
                json=lambda: {
                    "choices": [
                        {
                            "message": {
                                "content": '{"sections": [{"criterion": "Pertinencia científica y territorial (50%)", "content": "Texto técnico generado por el LLM institucional."}]}'
                            }
                        }
                    ]
                },
            )

    with patch.dict(
        "os.environ",
        {
            "LLM_PROVIDER": "groq",
            "LLM_API_BASE": "https://api.groq.com/openai/v1",
            "LLM_API_KEY": "gsk_test_fake",
            "LLM_MODEL": "openai/gpt-oss-20b",
        },
    ):
        get_settings.cache_clear()
        try:
            with patch("httpx.AsyncClient", return_value=FakeLlmClient()):
                draft_json = ctx.client.post(
                    f"/api/v1/opportunities/{opp_id}/proposal-draft",
                    headers=ctx.res,
                    json={"use_llm": True, "format": "json"},
                )
                assert draft_json.status_code == 200, draft_json.text
                assert draft_json.json()["mode"] == "llm"
                assert (
                    "Texto técnico generado por el LLM institucional."
                    in draft_json.json()["sections"][0]["content"]
                )

                draft_docx = ctx.client.post(
                    f"/api/v1/opportunities/{opp_id}/proposal-draft",
                    headers=ctx.res,
                    json={"use_llm": True, "format": "docx"},
                )
                assert draft_docx.status_code == 200
                assert draft_docx.content[:2] == b"PK"
        finally:
            get_settings.cache_clear()


def test_module_e_network_import_template_csv_and_xlsx(ctx):
    tpl = ctx.client.get("/api/v1/network/import-template?entity=groups", headers=ctx.res)
    assert tpl.status_code == 200
    assert "colciencias_code" in tpl.text

    csv_payload = (
        "name;colciencias_code;category;leader_name;leader_email;research_lines;keywords;gruplac_url\n"
        "Grupo Importado CSV;COL888111;A;Dr. Luis Mora;lmora@colmayor.edu.co;Inteligencia Artificial|Datos;ia|ml;https://scienti.minciencias.gov.co\n"
    ).encode("utf-8")

    r_csv = ctx.client.post(
        "/api/v1/network/import?entity=groups",
        headers=ctx.res,
        files={"file": ("grupos.csv", csv_payload, "text/csv")},
    )
    assert r_csv.status_code == 200, r_csv.text
    assert r_csv.json()["created"] == 1
    assert r_csv.json()["skipped"] == 0

    # Re-importing skips duplicate
    r_dup = ctx.client.post(
        "/api/v1/network/import?entity=groups",
        headers=ctx.res,
        files={"file": ("grupos.csv", csv_payload, "text/csv")},
    )
    assert r_dup.status_code == 200
    assert r_dup.json()["created"] == 0
    assert r_dup.json()["skipped"] == 1

    # XLSX import for partners
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["name", "partner_type", "country", "sector", "capabilities", "agreement_status"])
    ws.append(
        [
            "Hospital Alma Mater",
            "company",
            "Colombia",
            "Salud",
            "ensayos clinicos|salud digital",
            "active",
        ]
    )
    buf = io.BytesIO()
    wb.save(buf)

    r_xlsx = ctx.client.post(
        "/api/v1/network/import?entity=partners",
        headers=ctx.res,
        files={
            "file": (
                "aliados.xlsx",
                buf.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert r_xlsx.status_code == 200, r_xlsx.text
    assert r_xlsx.json()["created"] == 1
