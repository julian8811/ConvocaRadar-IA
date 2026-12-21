"""Comprehensive offline tests for the 5 Institutional Intelligence pillars."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select

from app.core.config import get_settings
from app.core.security import hash_password
from app.db.seed import seed
from app.db.session import SessionLocal
from app.main import app
from app.models import (
    Faculty,
    Opportunity,
    OpportunityStatus,
    Organization,
    ReportShareLink,
    Role,
    Source,
    SourceType,
    User,
)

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
        org_id = org.id
    finally:
        db.close()

    client = TestClient(app)
    r_adm = client.post("/api/v1/auth/login", json={"email": ADMIN_EMAIL, "password": PASSWORD})
    assert r_adm.status_code == 200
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
    return SimpleNamespace(client=client, adm=adm_headers, res=res_headers, org_id=org_id)


def _create_opp(db, org_id: str, *, title: str, url: str | None = None) -> Opportunity:
    from app.services import slugify

    opp = Opportunity(
        organization_id=org_id,
        title=title,
        slug=slugify(title),
        entity="MinCiencias",
        country="Colombia",
        categories=["investigación"],
        topics=["biotecnologia", "salud publica", "empresa"],
        description="Convocatoria nacional de biotecnología aplicada en salud y alianzas con empresas.",
        summary="Apoyo a grupos A1 y empresas del sector salud en proyectos de bioeconomía.",
        official_url=url,
        eligible_applicants=["Universidades en alianza con empresa o sector productivo"],
        evaluation_criteria=[
            "Pertinencia territorial y bioeconomía (40%)",
            "Equipo investigador y alianzas estratégicas (30%)",
            "Impacto e infraestructura de laboratorios (30%)",
        ],
        close_date=datetime.now(UTC).replace(tzinfo=None) + timedelta(days=20),
        status=OpportunityStatus.open.value,
        funding_amount_value=250000000.0,
        funding_amount_currency="COP",
        funding_amount_raw="COP 250.000.000",
        confidence_score=0.95,
    )
    db.add(opp)
    db.commit()
    db.refresh(opp)
    return opp


def test_alembic_0028_upgrade_and_downgrade(tmp_path):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import text
    from app.db.session import Base

    db_file = tmp_path / "alembic_0028_test.db"
    # Resolve against the repository layout instead of the current working
    # directory: pytest runs from apps/api, so a relative "apps/api/..." path
    # does not exist there.
    api_dir = Path(__file__).resolve().parents[1]
    repo_root = api_dir.parents[1]
    alembic_ini = str(api_dir / "alembic.ini")
    cfg = Config(alembic_ini)
    cfg.set_main_option("script_location", str(repo_root / "apps" / "api" / "migrations"))
    url = f"sqlite:///{db_file}"
    cfg.set_main_option("sqlalchemy.url", url)

    with patch.dict("os.environ", {"DATABASE_URL": url}):
        get_settings.cache_clear()
        try:
            engine = create_engine(url)
            Base.metadata.create_all(engine)
            new_tables = (
                "post_award_records",
                "report_share_links",
                "proposal_budgets",
                "institutional_assets",
                "external_partners",
                "research_groups",
            )
            with engine.begin() as conn:
                for tbl in new_tables:
                    conn.execute(text(f"DROP TABLE IF EXISTS {tbl}"))

            command.stamp(cfg, "0027_platform_complement_suite")
            command.upgrade(cfg, "0028_institutional_intelligence_suite")
            tables = set(inspect(engine).get_table_names())
            expected = set(new_tables)
            assert expected.issubset(tables)

            command.downgrade(cfg, "0027_platform_complement_suite")
            tables_after_down = set(inspect(engine).get_table_names())
            assert expected.isdisjoint(tables_after_down)

            command.upgrade(cfg, "head")
            tables_reup = set(inspect(engine).get_table_names())
            assert expected.issubset(tables_reup)
        finally:
            get_settings.cache_clear()


def test_pillar1_groups_partners_and_team_matching(ctx):
    db = SessionLocal()
    try:
        opp = _create_opp(db, ctx.org_id, title="Convocatoria Biotecnología y Salud Bioeconomía")
        opp_id = opp.id
    finally:
        db.close()

    g_res = ctx.client.post(
        "/api/v1/research-groups",
        headers=ctx.adm,
        json={
            "name": "GIBIO Biotecnología Colmayor",
            "colciencias_code": "COL0099112",
            "category": "A1",
            "leader_name": "Dra. Ana Pérez",
            "leader_email": "aperez@colmayor.edu.co",
            "research_lines": ["Biotecnología médica", "Salud pública"],
            "keywords": ["bioeconomia", "diagnostico"],
        },
    )
    assert g_res.status_code == 201, g_res.text
    group_id = g_res.json()["id"]

    p_res = ctx.client.post(
        "/api/v1/external-partners",
        headers=ctx.adm,
        json={
            "name": "BioTech Medellín SAS",
            "partner_type": "company",
            "country": "Colombia",
            "sector": "Salud y biotecnología",
            "capabilities": ["validacion clinica", "escalamiento bioeconomia"],
            "agreement_status": "active",
        },
    )
    assert p_res.status_code == 201, p_res.text
    partner_id = p_res.json()["id"]

    rec = ctx.client.get(f"/api/v1/opportunities/{opp_id}/recommended-team", headers=ctx.res)
    assert rec.status_code == 200, rec.text
    body = rec.json()
    assert any(
        item["group"]["id"] == group_id and item["score"] > 20
        for item in body["recommended_groups"]
    )
    assert any(
        item["partner"]["id"] == partner_id and item["score"] > 20
        for item in body["recommended_partners"]
    )
    assert len(body["alliance_notes"]) >= 1

    # Update & delete partner check
    upd = ctx.client.patch(
        f"/api/v1/external-partners/{partner_id}",
        headers=ctx.adm,
        json={"agreement_status": "mou"},
    )
    assert upd.status_code == 200
    assert upd.json()["agreement_status"] == "mou"


def test_pillar2_auto_fetch_tdr_and_budget_xlsx(ctx):
    db = SessionLocal()
    try:
        opp = _create_opp(
            db,
            ctx.org_id,
            title="Convocatoria con TdR Remotos",
            url="https://convocatorias.example.org/llamado-1",
        )
        opp_id = opp.id
    finally:
        db.close()

    minimal_pdf = (
        b"%PDF-1.4\n"
        b"1 0 obj<< /Type /Catalog /Pages 2 0 R >>endobj\n"
        b"2 0 obj<< /Type /Pages /Kids [3 0 R] /Count 1 >>endobj\n"
        b"3 0 obj<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] >>endobj\n"
        b"xref\n0 4\n0000000000 65535 f \n"
        b"0000000009 00000 n \n0000000058 00000 n \n0000000115 00000 n \n"
        b"trailer<< /Size 4 /Root 1 0 R >>\nstartxref\n190\n%%EOF\n"
    )

    class FakeResp:
        def __init__(self, url: str, content: bytes, content_type: str):
            self.url = url
            self.content = content
            self.text = content.decode("utf-8", errors="ignore")
            self.status_code = 200
            self.headers = {"content-type": content_type}

        def raise_for_status(self):
            return None

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url: str):
            if url.endswith(".pdf"):
                return FakeResp(url, minimal_pdf, "application/pdf")
            html = b'<html><body><a href="/docs/terminos-referencia.pdf">Descargar TDR PDF</a></body></html>'
            return FakeResp(url, html, "text/html")

    with patch("app.services.tdr_ingestor.httpx.AsyncClient", FakeAsyncClient):
        r1 = ctx.client.post(
            f"/api/v1/opportunities/{opp_id}/documents/auto-fetch",
            headers=ctx.adm,
            json={"max_files": 2, "run_analysis": True},
        )
        assert r1.status_code == 200, r1.text
        d1 = r1.json()
        assert len(d1["downloaded"]) == 1
        assert d1["downloaded"][0]["deduplicated"] is False

        # Second call deduplicates by SHA-256
        r2 = ctx.client.post(
            f"/api/v1/opportunities/{opp_id}/documents/auto-fetch",
            headers=ctx.adm,
            json={"max_files": 2, "run_analysis": False},
        )
        assert r2.status_code == 200
        assert r2.json()["downloaded"][0]["deduplicated"] is True

    # Budget planner + XLSX export
    put_b = ctx.client.put(
        f"/api/v1/opportunities/{opp_id}/budget",
        headers=ctx.res,
        json={
            "currency": "COP",
            "notes": "Contrapartida institucional Colmayor 20%",
            "items": [
                {
                    "rubro": "Personal investigador",
                    "description": "Investigadores principales",
                    "requested_amount": 80000000,
                    "cofinancing_cash": 10000000,
                    "cofinancing_inkind": 10000000,
                }
            ],
        },
    )
    assert put_b.status_code == 200, put_b.text
    b_data = put_b.json()
    assert b_data["total_requested"] == 80000000.0
    assert b_data["total_project"] == 100000000.0
    assert b_data["cofinancing_ratio_pct"] == 20.0

    xlsx_resp = ctx.client.get(
        f"/api/v1/opportunities/{opp_id}/budget/export.xlsx", headers=ctx.res
    )
    assert xlsx_resp.status_code == 200
    assert xlsx_resp.content[:2] == b"PK"


def test_pillar3_institutional_memory_and_proposal_copilot(ctx):
    db = SessionLocal()
    try:
        opp = _create_opp(db, ctx.org_id, title="Fomento Infraestructura Biotecnología 2026")
        opp_id = opp.id
    finally:
        db.close()

    asset = ctx.client.post(
        "/api/v1/institutional-assets",
        headers=ctx.adm,
        json={
            "asset_type": "laboratory",
            "title": "Laboratorio de Genómica Aplicada Colmayor",
            "description": "Equipamiento PCR en tiempo real y secuenciación para bioeconomía y salud.",
            "tags": ["biotecnologia", "laboratorios", "bioeconomia"],
        },
    )
    assert asset.status_code == 201, asset.text

    draft_json = ctx.client.post(
        f"/api/v1/opportunities/{opp_id}/proposal-draft",
        headers=ctx.res,
        json={"project_title": "Plataforma Regional de Bioeconomía", "format": "json"},
    )
    assert draft_json.status_code == 200, draft_json.text
    body = draft_json.json()
    assert body["project_title"] == "Plataforma Regional de Bioeconomía"
    assert len(body["sections"]) == 3
    assert "Laboratorio de Genómica Aplicada Colmayor" in body["matched_assets"]

    draft_md = ctx.client.post(
        f"/api/v1/opportunities/{opp_id}/proposal-draft",
        headers=ctx.res,
        json={"format": "md"},
    )
    assert draft_md.status_code == 200
    assert "text/markdown" in draft_md.headers["content-type"]
    assert "# Borrador Estructurado de Propuesta" in draft_md.text


def test_pillar4_quick_capture_sso_and_public_share_links(ctx):
    # 1. Quick Capture (pasted text)
    qc = ctx.client.post(
        "/api/v1/opportunities/quick-capture",
        headers=ctx.res,
        json={
            "title": "Beca Innovación Social Antioquia 2026",
            "entity": "Gobernación de Antioquia",
            "country": "Colombia",
            "raw_text": "Convocatoria abierta para proyectos de educación y tecnología social hasta COP 120.000.000.",
        },
    )
    assert qc.status_code == 201, qc.text
    assert qc.json()["title"] == "Beca Innovación Social Antioquia 2026"

    # 2. Institutional SSO OIDC (config + login + callback with mocked httpx)
    with patch.dict(
        "os.environ",
        {
            "SSO_PROVIDER": "entra",
            "SSO_CLIENT_ID": "test-client-123",
            "SSO_CLIENT_SECRET": "test-secret-456",
            "SSO_ALLOWED_DOMAINS": "colmayor.edu.co",
            "SSO_DEFAULT_ORG_ID": ctx.org_id,
        },
    ):
        get_settings.cache_clear()
        try:
            cfg_res = ctx.client.get("/api/v1/auth/sso/config")
            assert cfg_res.status_code == 200
            assert cfg_res.json()["enabled"] is True
            assert cfg_res.json()["provider"] == "entra"

            login_res = ctx.client.get("/api/v1/auth/sso/login", follow_redirects=False)
            assert login_res.status_code == 302
            loc = login_res.headers["location"]
            assert "login.microsoftonline.com" in loc
            state = loc.split("state=")[1].split("&")[0]

            class FakeSsoClient:
                def __init__(self, email_to_return: str):
                    self.email_to_return = email_to_return

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *args):
                    return False

                async def post(self, *args, **kwargs):
                    return SimpleNamespace(
                        status_code=200,
                        raise_for_status=lambda: None,
                        json=lambda: {"id_token": "unverified.jwt.payload", "access_token": "acc"},
                    )

                async def get(self, *args, **kwargs):
                    email = self.email_to_return
                    return SimpleNamespace(
                        status_code=200,
                        json=lambda: {"email": email, "name": "Docente Colmayor"},
                    )

            # Disallowed domain -> 403
            with patch("httpx.AsyncClient", return_value=FakeSsoClient("externo@gmail.com")):
                bad_cb = ctx.client.get(
                    f"/api/v1/auth/sso/callback?code=c1&state={state}", follow_redirects=False
                )
                assert bad_cb.status_code == 403

            # Allowed domain -> 302 + HttpOnly cookie + auto-provisioned researcher
            with patch(
                "httpx.AsyncClient", return_value=FakeSsoClient("docente.sso@colmayor.edu.co")
            ):
                ok_cb = ctx.client.get(
                    f"/api/v1/auth/sso/callback?code=c2&state={state}", follow_redirects=False
                )
                assert ok_cb.status_code == 302
                assert "convocaradar_token=" in ok_cb.headers.get("set-cookie", "")

            db = SessionLocal()
            try:
                provisioned = db.scalar(select(User).where(User.email == "docente.sso@colmayor.edu.co"))
                assert provisioned is not None
                assert provisioned.organization_id == ctx.org_id
                db.add(
                    Organization(
                        name="Otra Institución",
                        slug="otra-institucion-sso",
                        type="university",
                        country="Colombia",
                    )
                )
                db.commit()
            finally:
                db.close()

            os.environ.pop("SSO_DEFAULT_ORG_ID", None)
            get_settings.cache_clear()
            with patch(
                "httpx.AsyncClient", return_value=FakeSsoClient("nuevo.sso@colmayor.edu.co")
            ):
                ambiguous = ctx.client.get(
                    f"/api/v1/auth/sso/callback?code=c3&state={state}", follow_redirects=False
                )
                assert ambiguous.status_code == 403
        finally:
            get_settings.cache_clear()

    # 3. Faculty bulletin + expiring share links (404 revoked / 410 expired / 200 public)
    db = SessionLocal()
    try:
        fac = db.scalar(select(Faculty).where(Faculty.organization_id == ctx.org_id))
        assert fac is not None
        fac_id = fac.id
    finally:
        db.close()

    bul = ctx.client.post(
        "/api/v1/reports/faculty-bulletin",
        headers=ctx.res,
        json={"faculty_id": fac_id, "create_share_link": True, "expires_in_days": 7},
    )
    assert bul.status_code == 201, bul.text
    bul_data = bul.json()
    assert bul_data["share_link"] is not None
    token = bul_data["share_link"]["token"]
    link_id = bul_data["share_link"]["id"]

    # Public client WITHOUT auth headers or CSRF
    pub_client = TestClient(app)
    pub_ok = pub_client.get(f"/api/v1/public/reports/{token}")
    assert pub_ok.status_code == 200
    assert "text/html" in pub_ok.headers["content-type"]

    # Check view_count incremented and expired check returns 410
    db = SessionLocal()
    try:
        link_row = db.scalar(select(ReportShareLink).where(ReportShareLink.token == token))
        assert link_row is not None and link_row.view_count == 1
        link_row.expires_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=1)
        db.commit()
    finally:
        db.close()

    pub_expired = pub_client.get(f"/api/v1/public/reports/{token}")
    assert pub_expired.status_code == 410

    # Revoke returns 404
    db = SessionLocal()
    try:
        link_row = db.scalar(select(ReportShareLink).where(ReportShareLink.token == token))
        assert link_row is not None
        link_row.expires_at = datetime.now(UTC).replace(tzinfo=None) + timedelta(days=3)
        db.commit()
    finally:
        db.close()

    rev = ctx.client.delete(f"/api/v1/reports/share-links/{link_id}", headers=ctx.res)
    assert rev.status_code == 204
    assert pub_client.get(f"/api/v1/public/reports/{token}").status_code == 404


def test_pillar5_selector_diagnostics_and_post_award(ctx):
    db = SessionLocal()
    try:
        src = Source(
            organization_id=ctx.org_id,
            key="test-diag-source",
            name="Fuente HTML Diagnóstico",
            country="Colombia",
            region="LatAm",
            category=["ciencia"],
            source_type=SourceType.html.value,
            base_url="https://fuente.example.org/convocatorias",
            allowed_domains=["fuente.example.org"],
            connector_config={"selectors": {"item": ".old-broken"}},
        )
        db.add(src)
        opp = _create_opp(db, ctx.org_id, title="Convocatoria Seguimiento Post-Adjudicación")
        db.commit()
        src_id = src.id
        opp_id = opp.id
    finally:
        db.close()

    sample_html = """
    <html><body><main>
      <article class="convocatoria"><h3><a href="/c/1">Convocatoria Nacional Ciencia Viva 2026</a></h3></article>
      <article class="convocatoria"><h3><a href="/c/2">Beca Investigación en Salud Pública</a></h3></article>
      <article class="convocatoria"><h3><a href="/c/3">Fondo Innovación Tecnológica Territorial</a></h3></article>
    </main></body></html>
    """

    class FakeDiagClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url: str):
            return SimpleNamespace(url=url, status_code=200, text=sample_html)

    with patch(
        "app.services.selector_diagnostics.httpx.AsyncClient", return_value=FakeDiagClient()
    ):
        # Researcher cannot persist selectors with apply=true
        res_forbidden = ctx.client.post(
            f"/api/v1/sources/{src_id}/diagnose-selectors",
            headers=ctx.res,
            json={"apply": True},
        )
        assert res_forbidden.status_code == 403

        # Admin diagnoses and applies top candidate selector
        diag = ctx.client.post(
            f"/api/v1/sources/{src_id}/diagnose-selectors",
            headers=ctx.adm,
            json={"apply": True},
        )
        assert diag.status_code == 200, diag.text
        d_body = diag.json()
        assert d_body["reachable"] is True
        assert d_body["applied"] is True
        assert len(d_body["candidates"]) >= 1

    # Post-Award tracking syncs awarded_amount + won user_status
    pa = ctx.client.post(
        "/api/v1/post-award",
        headers=ctx.res,
        json={
            "opportunity_id": opp_id,
            "project_title": "Proyecto Diagnóstico Rápido Colmayor",
            "outcome": "awarded",
            "awarded_amount": 180000000,
            "currency": "COP",
            "evaluator_feedback": "Excelente coherencia metodológica.",
            "lessons_learned": "Incluir carta de compromiso empresarial desde fase 1.",
            "deliverables": [
                {"title": "Informe técnico parcial", "status": "pending", "notes": ""}
            ],
        },
    )
    assert pa.status_code == 201, pa.text
    pa_id = pa.json()["id"]

    opp_after = ctx.client.get(f"/api/v1/opportunities/{opp_id}", headers=ctx.res)
    assert opp_after.status_code == 200
    assert opp_after.json()["user_status"] == "won"
    assert opp_after.json()["awarded_amount"] == 180000000.0

    opp_pa = ctx.client.get(f"/api/v1/opportunities/{opp_id}/post-award", headers=ctx.res)
    assert opp_pa.status_code == 200
    assert len(opp_pa.json()) == 1

    del_pa = ctx.client.delete(f"/api/v1/post-award/{pa_id}", headers=ctx.res)
    assert del_pa.status_code == 204
