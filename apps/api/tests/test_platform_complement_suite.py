"""Comprehensive tests for Waves 1-3 platform complement features."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select

from app.core.email import send_email
from app.core.security import hash_password
from app.db.seed import seed
from app.db.session import SessionLocal
from app.main import app
from app.models import (
    Alert,
    Faculty,
    InstitutionalAxis,
    Opportunity,
    OpportunityDocument,
    OpportunityRevision,
    OpportunityStatus,
    Organization,
    Role,
    User,
)
from app.services.decision_ai import (
    analyze_tdr_text,
    answer_opportunity_question,
    evaluate_eligibility,
)
from app.services.notifications import dispatch_alert

ADMIN_EMAIL = "admin@convocaradar.io"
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
        admin = db.scalar(select(User).where(User.email == ADMIN_EMAIL))
        if not admin:
            admin = User(
                email=ADMIN_EMAIL,
                name="Admin User",
                password_hash=hash_password(PASSWORD),
                role=Role.admin.value,
                organization_id=org.id,
            )
            db.add(admin)
        researcher = db.scalar(select(User).where(User.email == RESEARCHER_EMAIL))
        if not researcher:
            researcher = User(
                email=RESEARCHER_EMAIL,
                name="Researcher User",
                password_hash=hash_password(PASSWORD),
                role=Role.researcher.value,
                organization_id=org.id,
            )
            db.add(researcher)
        db.commit()
    finally:
        db.close()

    client = TestClient(app)
    r_adm = client.post("/api/v1/auth/login", json={"email": ADMIN_EMAIL, "password": PASSWORD})
    assert r_adm.status_code == 200
    # Login also sets the session cookie on the TestClient, so every mutating
    # request must carry the CSRF header (verify_csrf skips only cookie-less
    # requests). The sibling suites send it for the same reason.
    adm_headers = {
        "Authorization": f"Bearer {r_adm.json()['access_token']}",
        "X-CSRF-Protection": "1",
    }

    r_res = client.post(
        "/api/v1/auth/login", json={"email": RESEARCHER_EMAIL, "password": PASSWORD}
    )
    assert r_res.status_code == 200
    res_headers = {
        "Authorization": f"Bearer {r_res.json()['access_token']}",
        "X-CSRF-Protection": "1",
    }
    # _extract_token prefers the cookie over the Authorization header, and the
    # second login above overwrote the client cookie with the researcher's
    # token. Drop it so each request authenticates with its own Bearer token.
    client.cookies.clear()
    return SimpleNamespace(client=client, adm=adm_headers, res=res_headers)


def _create_opp(
    db, org_id: str, *, title: str, close_days: int = 10, amount: float | None = 50000.0
):
    close_dt = datetime.now(UTC).replace(tzinfo=None) + timedelta(days=close_days)
    opp = Opportunity(
        organization_id=org_id,
        title=title,
        slug=f"slug-{title[:20].lower().replace(' ', '-')}-{close_days}",
        entity="Minciencias",
        country="Colombia",
        sector="ciencia",
        summary="Convocatoria de investigación aplicada e innovación en salud y biotecnología para IES.",
        status=OpportunityStatus.open.value,
        close_date=close_dt,
        funding_amount_value=amount,
        funding_amount_currency="USD" if amount else None,
        funding_amount_raw=f"USD {int(amount)}" if amount else None,
        official_url="https://minciencias.gov.co/convocatoria-test",
        eligible_applicants=["Universidades e IES acreditadas"],
        requirements=["Carta de aval institucional", "Presupuesto detallado"],
        documents_required=["Formato de propuesta técnica", "Certificado de existencia"],
        confidence_score=0.9,
    )
    db.add(opp)
    db.flush()
    return opp


class TestWave1MatchingAlertsAndDiscovery:
    def test_resend_failure_falls_back_to_smtp(self) -> None:
        fake_settings = SimpleNamespace(
            resend_api_key="re_test_key",
            resend_from="from@example.com",
            smtp_host="smtp.example.com",
            smtp_port=587,
            smtp_use_tls=True,
            smtp_user="u",
            smtp_password="p",
            smtp_from="smtp@example.com",
        )
        fake_resp = MagicMock(is_error=True, status_code=403, text="domain not verified")
        smtp_ctx = MagicMock()
        with (
            patch("app.core.email.get_settings", return_value=fake_settings),
            patch("app.core.email.httpx.post", return_value=fake_resp),
            patch("app.core.email.smtplib.SMTP", return_value=smtp_ctx) as smtp_cls,
        ):
            result = send_email(recipient="dest@example.com", subject="Hi", message="Body")
        assert result.status == "sent"
        assert "SMTP" in result.detail
        smtp_cls.assert_called_once()

    def test_multichannel_dispatch_teams_slack_webhook(self) -> None:
        alert = Alert(
            id="a-1",
            organization_id="o-1",
            alert_type="test",
            channel="teams",
            recipient="https://hooks.example.com/teams",
            subject="Alerta Colmayor",
            message="Cierre en 7 días",
        )
        ok_resp = MagicMock(is_error=False, status_code=200)
        with (
            patch("app.services.notifications.is_public_http_url", return_value=True),
            patch("app.services.notifications.httpx.post", return_value=ok_resp) as post_mock,
        ):
            res_teams = dispatch_alert(alert)
            alert.channel = "slack"
            res_slack = dispatch_alert(alert)
            alert.channel = "webhook"
            res_hook = dispatch_alert(alert)
        assert res_teams.status == "sent"
        assert res_slack.status == "sent"
        assert res_hook.status == "sent"
        assert post_mock.call_count == 3

    def test_deadlines_saved_searches_compare_revisions_ics(self, ctx) -> None:
        db = SessionLocal()
        try:
            org = db.scalar(select(Organization).where(Organization.slug == ORG_SLUG))
            assert org is not None
            opp1 = _create_opp(
                db, org.id, title="Convocatoria Salud Genómica", close_days=5, amount=80000.0
            )
            opp2 = _create_opp(
                db,
                org.id,
                title="Convocatoria Arquitectura Sostenible",
                close_days=12,
                amount=40000.0,
            )
            db.add(
                OpportunityRevision(
                    opportunity_id=opp1.id,
                    field="close_date",
                    old_value="2026-11-30",
                    new_value="2026-12-10",
                )
            )
            db.commit()
            opp1_id, opp2_id = opp1.id, opp2.id
        finally:
            db.close()

        # Deadlines generation
        r_dl = ctx.client.post("/api/v1/alerts/generate-deadlines", headers=ctx.adm)
        assert r_dl.status_code == 200
        assert len(r_dl.json()) >= 2

        # Revisions timeline
        r_rev = ctx.client.get(f"/api/v1/opportunities/{opp1_id}/revisions", headers=ctx.adm)
        assert r_rev.status_code == 200
        assert r_rev.json()[0]["field"] == "close_date"

        # Compare endpoint
        r_cmp = ctx.client.get(
            f"/api/v1/opportunities/compare?ids={opp1_id},{opp2_id}", headers=ctx.adm
        )
        assert r_cmp.status_code == 200
        assert len(r_cmp.json()) == 2

        # Single & catalog ICS calendar
        r_ics = ctx.client.get(f"/api/v1/opportunities/{opp1_id}/calendar.ics", headers=ctx.adm)
        assert r_ics.status_code == 200
        assert "BEGIN:VCALENDAR" in r_ics.text
        assert "BEGIN:VEVENT" in r_ics.text
        assert "TRIGGER:-P7D" in r_ics.text

        # Saved Search CRUD & run
        r_sub = ctx.client.post(
            "/api/v1/saved-searches",
            json={"name": "Salud Colmayor", "filters": {"search": "Salud"}, "channel": "email"},
            headers=ctx.adm,
        )
        assert r_sub.status_code == 200
        sub_id = r_sub.json()["id"]
        r_run = ctx.client.post(f"/api/v1/saved-searches/{sub_id}/run", headers=ctx.adm)
        assert r_run.status_code == 200
        assert len(r_run.json()) >= 1
        assert (
            ctx.client.delete(f"/api/v1/saved-searches/{sub_id}", headers=ctx.adm).status_code
            == 204
        )

    def test_faculty_match_batch_endpoint(self, ctx) -> None:
        db = SessionLocal()
        try:
            org = db.scalar(select(Organization).where(Organization.slug == ORG_SLUG))
            assert org is not None
            opp = _create_opp(
                db, org.id, title="Biotecnología y Salud Pública Colmayor", close_days=14
            )
            db.commit()
            opp_id = opp.id
        finally:
            db.close()

        r_batch = ctx.client.post("/api/v1/faculties/matches/run-batch?limit=25", headers=ctx.adm)
        assert r_batch.status_code == 200
        assert r_batch.json()["processed"] >= 1
        r_matches = ctx.client.get(f"/api/v1/opportunities/{opp_id}/matches", headers=ctx.adm)
        assert r_matches.status_code == 200


class TestWave2CollaborationAndRbac:
    def test_workflow_checklist_notes_members_endorsements_calendar(self, ctx) -> None:
        db = SessionLocal()
        try:
            org = db.scalar(select(Organization).where(Organization.slug == ORG_SLUG))
            fac = db.scalar(select(Faculty).where(Faculty.organization_id == org.id).limit(1))
            assert org is not None
            opp = _create_opp(
                db, org.id, title="Fondo Innovación Territorial", close_days=4, amount=120000.0
            )
            db.commit()
            opp_id = opp.id
            fac_id = fac.id if fac else None
        finally:
            db.close()

        # Members & RBAC role enforcement
        r_members = ctx.client.get("/api/v1/organizations/current/members", headers=ctx.adm)
        assert r_members.status_code == 200
        researcher_row = next(m for m in r_members.json() if m["email"] == RESEARCHER_EMAIL)
        assert (
            ctx.client.patch(
                f"/api/v1/organizations/current/members/{researcher_row['id']}/role",
                json={"role": "manager"},
                headers=ctx.res,
            ).status_code
            == 403
        )

        # Workflow update & Kanban board
        r_wf = ctx.client.patch(
            f"/api/v1/opportunities/{opp_id}/workflow",
            json={
                "user_status": "drafting",
                "assigned_to_user_id": researcher_row["id"],
                "lead_faculty_id": fac_id,
            },
            headers=ctx.adm,
        )
        assert r_wf.status_code == 200
        assert r_wf.json()["user_status"] == "drafting"
        r_board = ctx.client.get("/api/v1/pipeline/board", headers=ctx.adm)
        assert r_board.status_code == 200
        drafting_col = next(c for c in r_board.json()["columns"] if c["stage"] == "drafting")
        assert any(it["id"] == opp_id for it in drafting_col["items"])

        # Auto-seeded Checklist + toggle + create
        r_chk = ctx.client.get(f"/api/v1/opportunities/{opp_id}/checklist", headers=ctx.adm)
        assert r_chk.status_code == 200
        assert len(r_chk.json()) >= 2
        first_item = r_chk.json()[0]["id"]
        r_chk_upd = ctx.client.patch(
            f"/api/v1/opportunities/{opp_id}/checklist/{first_item}",
            json={"completed": True},
            headers=ctx.adm,
        )
        assert r_chk_upd.status_code == 200
        assert r_chk_upd.json()["completed"] is True

        # Notes with @mentions
        r_note = ctx.client.post(
            f"/api/v1/opportunities/{opp_id}/notes",
            json={"content": "Revisar presupuesto con @decano_salud antes del viernes."},
            headers=ctx.res,
        )
        assert r_note.status_code == 200
        assert "decano_salud" in r_note.json()["mentions"]

        # Endorsements: researcher submits, researcher cannot approve (403), admin approves
        r_end = ctx.client.post(
            f"/api/v1/opportunities/{opp_id}/endorsements",
            json={
                "project_title": "Bioprocesos Sostenibles",
                "research_group": "GIBI",
                "faculty_id": fac_id,
            },
            headers=ctx.res,
        )
        assert r_end.status_code == 200
        end_id = r_end.json()["id"]
        assert (
            ctx.client.patch(
                f"/api/v1/endorsements/{end_id}",
                json={"status": "approved"},
                headers=ctx.res,
            ).status_code
            == 403
        )
        r_app = ctx.client.patch(
            f"/api/v1/endorsements/{end_id}",
            json={"status": "approved", "reviewer_notes": "Aprobado por Vicerrectoría"},
            headers=ctx.adm,
        )
        assert r_app.status_code == 200
        assert r_app.json()["status"] == "approved"

        # Monthly calendar JSON
        month_str = (datetime.now(UTC) + timedelta(days=4)).strftime("%Y-%m")
        r_cal = ctx.client.get(f"/api/v1/calendar/events?month={month_str}", headers=ctx.adm)
        assert r_cal.status_code == 200
        assert any(e["opportunity_id"] == opp_id for e in r_cal.json())


class TestWave3DecisionAiRoiAndMigration:
    def test_tdr_analyzer_and_grounded_qa(self) -> None:
        doc = OpportunityDocument(
            id="doc-1",
            opportunity_id="opp-1",
            file_name="terminos_referencia.pdf",
            file_type="application/pdf",
            text_content=(
                "Los rubros financiables incluyen personal investigador, equipos de laboratorio y movilidad académica.\n"
                "Se exige contrapartida institucional mínima del 20% en especie o efectivo.\n"
                "Criterios de evaluación: calidad técnica 50 puntos, pertinencia territorial 30 puntos."
            ),
        )
        opp = Opportunity(
            id="opp-1",
            title="Convocatoria Investigación Aplicada",
            entity="Minciencias",
            country="Colombia",
            summary="Financia proyectos de I+D+i en universidades acreditadas.",
            eligible_applicants=["Instituciones de Educación Superior"],
        )
        analysis = analyze_tdr_text(doc, doc.text_content)
        assert analysis["cofinancing_required"] is not None
        assert len(analysis["eligible_expenses"]) >= 1
        assert len(analysis["evaluation_rubric"]) >= 1

        grounded = answer_opportunity_question(
            opp, [doc], "¿Exige contrapartida y qué rubros cubre?"
        )
        assert grounded["grounded"] is True
        assert len(grounded["citations"]) >= 1

        ungrounded = answer_opportunity_question(
            opp, [doc], "¿Incluye vuelos en primera clase a la Antártida?"
        )
        assert ungrounded["grounded"] is False

    def test_eligibility_brief_and_roi_endpoints(self, ctx) -> None:
        db = SessionLocal()
        try:
            org = db.scalar(select(Organization).where(Organization.slug == ORG_SLUG))
            assert org is not None
            opp = _create_opp(
                db,
                org.id,
                title="Beca Universidad e Investigación Colmayor",
                close_days=18,
                amount=95000.0,
            )
            opp.user_status = "won"
            opp.awarded_amount = 95000.0
            db.commit()
            opp_id = opp.id
        finally:
            db.close()

        # Go / No-Go
        r_elig = ctx.client.post(
            f"/api/v1/opportunities/{opp_id}/eligibility-check", headers=ctx.adm
        )
        assert r_elig.status_code == 200
        assert r_elig.json()["verdict"] in {"go", "conditional", "no_go"}

        # Brief Markdown & HTML
        r_md = ctx.client.get(f"/api/v1/opportunities/{opp_id}/brief?format=md", headers=ctx.adm)
        assert r_md.status_code == 200
        assert "Ficha Ejecutiva de Postulación" in r_md.text
        r_html = ctx.client.get(
            f"/api/v1/opportunities/{opp_id}/brief?format=html", headers=ctx.adm
        )
        assert r_html.status_code == 200
        assert "Cronograma inverso sugerido" in r_html.text

        # ROI dashboard
        r_roi = ctx.client.get("/api/v1/dashboard/roi", headers=ctx.adm)
        assert r_roi.status_code == 200
        data = r_roi.json()
        assert data["won_count"] >= 1
        assert data["awarded_total_amount"] >= 95000.0

        # Enrich Spanish dry run
        r_es = ctx.client.post(
            "/api/v1/admin/opportunities/enrich-spanish?limit=10&dry_run=true", headers=ctx.adm
        )
        assert r_es.status_code == 200
        assert r_es.json()["dry_run"] is True

    def test_alembic_0027_schema_columns_and_tables(self) -> None:
        db_url = SessionLocal.kw["bind"].url
        insp = inspect(create_engine(db_url))
        tables = set(insp.get_table_names())
        for tbl in (
            "opportunity_notes",
            "opportunity_checklist_items",
            "saved_searches",
            "endorsement_requests",
        ):
            assert tbl in tables
        opp_cols = {c["name"] for c in insp.get_columns("opportunities")}
        assert {"assigned_to_user_id", "lead_faculty_id", "awarded_amount"}.issubset(opp_cols)
