"""T5 (S2): backfill reanudable que re-deriva la clasificación por facultad.

Los 2.331 matches de producción se quedaron como ``suggested`` (L3) y el
clasificador nuevo los re-deriva en background, por lotes y con control de
cuota. Lo que estas pruebas fijan:

* el selector toma las convocatorias **sin ningún match confirmado** (sin fila,
  o todas ``suggested``/``rejected``): lo que una persona confirmó no se toca;
* un lote respeta ``limit`` y devuelve un cursor con el que se reanuda donde
  se quedó (``match_opportunity`` no mueve ``opportunities.updated_at``, así
  que sin cursor la segunda pasada repetiría la cabeza de la cola);
* si el LLM devuelve ``None`` (proveedor caído, cooldown por 429, validación)
  el lote se **detiene** y reporta ``llm_unavailable``: no escribe ni un match
  de puro coseno, que es el ruido que S5 describe;
* correrlo dos veces refresca la fila existente, no la duplica.

El módulo monta su propia base SQLite en ``tmp_path_factory`` y la inyecta con
``app.dependency_overrides[get_db]``, y cada prueba usa una organización nueva
para que el selector (que filtra por organización) no vea filas de otra. La
base compartida de la suite no se toca: una tarea previa la envenenó sembrando
fixtures en ella.
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, func, select
from sqlalchemy.orm import Session

from app.core import ai as ai_module
from app.core.config import get_settings
from app.core.security import hash_password
from app.db.session import Base, get_db
from app.main import app
from app.models import (
    Faculty,
    FacultyProfile,
    InstitutionalAxis,
    Opportunity,
    OpportunityAxisMatch,
    OpportunityEmbedding,
    OpportunityStatus,
    Organization,
    Role,
    User,
)
from app.services.matching import (
    BACKFILL_LLM_FAILURE_LIMIT,
    classify_opportunity,
    match_opportunity,
    parse_faculty_backfill_cursor,
    rederive_faculty_batch,
)

PASSWORD = "ConvocaRadarLocal123!"
ENDPOINT = "/api/v1/ops/faculty-matches/rederive"
BASE_TIME = datetime(2025, 1, 1, 8, 0, 0)
VERDICT = {"faculty": "F2", "axis": "investigacion", "llm_score": 0.9, "reasons": ["fixture T5"]}


# ── Base de datos privada del módulo ────────────────────────────────────────


@pytest.fixture(scope="module")
def engine(tmp_path_factory: pytest.TempPathFactory) -> Generator[Engine, None, None]:
    """Base SQLite desechable del módulo (en tmp, fuera del worktree)."""
    db_dir = tmp_path_factory.mktemp("t5-backfill")
    eng = create_engine(
        f"sqlite:///{db_dir / 'faculty-backfill.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(eng)
    try:
        yield eng
    finally:
        eng.dispose()


@pytest.fixture(scope="module")
def isolated_app(engine: Engine) -> Generator[None, None, None]:
    """Hace que la app use ``engine`` en vez de la base compartida de pytest."""

    def _override() -> Generator[Session, None, None]:
        session = Session(engine)
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = _override
    try:
        yield None
    finally:
        app.dependency_overrides.pop(get_db, None)


def _profile_embedding(seed: int, dimensions: int) -> list[float]:
    """Vector determinista y benigno (sin red: no depende del gateway)."""
    return [((seed + i) % 7) / 7.0 + 0.01 for i in range(dimensions)]


@pytest.fixture(scope="module")
def catalog(engine: Engine, isolated_app: None) -> SimpleNamespace:
    """Facultades F1/F2, eje y perfil con embedding: el clasificador los necesita."""
    tag = uuid4().hex[:10]
    dimensions = get_settings().embedding_dimensions or 64
    db = Session(engine)
    try:
        axis = InstitutionalAxis(
            key=f"t5-axis-{tag}",
            label="Eje de prueba T5",
            description="Investigación aplicada",
        )
        faculty_out = Faculty(
            key="F2",
            name="Facultad de Arquitectura e Ingeniería",
            slug=f"t5-fac-f2-{tag}",
        )
        faculty_other = Faculty(
            key="F1",
            name="Facultad de Administración",
            slug=f"t5-fac-f1-{tag}",
        )
        db.add_all([axis, faculty_out, faculty_other])
        db.flush()
        profile = FacultyProfile(
            faculty_id=faculty_out.id,
            axis_id=axis.id,
            description="Ingeniería, catastro, PBOT",
            embedding=_profile_embedding(3, dimensions),
            threshold=0.52,
            color="#0e7490",
            version=1,
        )
        db.add(profile)
        db.commit()
        ids = SimpleNamespace(
            engine=engine,
            axis_id=axis.id,
            axis_key=axis.key,
            faculty_f2=faculty_out.id,
            faculty_f1=faculty_other.id,
            profile_id=profile.id,
            dimensions=dimensions,
        )
    finally:
        db.close()
    return ids


@pytest.fixture
def org(engine: Engine, catalog: SimpleNamespace) -> SimpleNamespace:
    """Organización nueva por prueba (aislamiento del selector) + admin."""
    tag = uuid4().hex[:10]
    db = Session(engine)
    try:
        organization = Organization(
            name=f"Universidad Backfill {tag}",
            slug=f"t5-org-{tag}",
            type="university",
            country="Colombia",
        )
        db.add(organization)
        db.flush()
        admin = User(
            email=f"t5-admin-{tag}@convocaradar.io",
            name="Admin Backfill",
            password_hash=hash_password(PASSWORD),
            role=Role.admin.value,
            organization_id=organization.id,
        )
        viewer = User(
            email=f"t5-viewer-{tag}@convocaradar.io",
            name="Lector Backfill",
            password_hash=hash_password(PASSWORD),
            role=Role.viewer.value,
            organization_id=organization.id,
        )
        db.add_all([admin, viewer])
        db.commit()
        ids = SimpleNamespace(
            id=organization.id,
            admin_email=admin.email,
            viewer_email=viewer.email,
        )
    finally:
        db.close()
    return ids


# ── Helpers ─────────────────────────────────────────────────────────────────


def _enable_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_CLASSIFICATION_ENABLED", "true")
    get_settings.cache_clear()


def _install_llm(monkeypatch: pytest.MonkeyPatch, verdicts: dict[str, dict | None]) -> list[str]:
    """Stub de ``classify_faculty_llm``: veredicto por título, ``None`` si no.

    Devuelve la lista de textos que recibió, para poder afirmar qué
    convocatorias se visitaron (y cuáles nunca se tocaron).
    """
    calls: list[str] = []

    async def _fake(text: str) -> dict | None:
        calls.append(text)
        for marker, verdict in verdicts.items():
            if marker in text:
                return verdict
        return None

    monkeypatch.setattr(ai_module, "classify_faculty_llm", _fake)
    return calls


def _seed_opportunity(
    db: Session,
    organization_id: str,
    tag: str,
    name: str,
    *,
    minutes: int,
) -> Opportunity:
    opp = Opportunity(
        organization_id=organization_id,
        title=f"Convocatoria de investigación aplicada en ingeniería civil {name} {tag}",
        slug=f"t5-opp-{name}-{tag}",
        entity="MinCiencias",
        country="Colombia",
        status=OpportunityStatus.open.value,
        categories=["investigacion"],
        topics=["ingenieria"],
        summary="Apoyo a proyectos de investigación aplicada para grupos universitarios.",
        description="Convocatoria de I+D para universidades.",
        raw_text="investigacion aplicada ingenieria universidad",
        updated_at=BASE_TIME + timedelta(minutes=minutes),
    )
    db.add(opp)
    db.flush()
    return opp


def _seed_match(
    db: Session,
    catalog: SimpleNamespace,
    organization_id: str,
    opportunity_id: str,
    *,
    faculty_id: str | None = None,
    status: str = "suggested",
    verified_by: str | None = None,
    final_score: float = 0.52,
    reasons: list[str] | None = None,
) -> OpportunityAxisMatch:
    match = OpportunityAxisMatch(
        organization_id=organization_id,
        opportunity_id=opportunity_id,
        faculty_id=faculty_id or catalog.faculty_f2,
        axis_id=catalog.axis_id,
        embedding_score=0.52,
        llm_score=None,
        final_score=final_score,
        reasons=reasons or ["cosine 0.520 >= threshold 0.52 for axis legado"],
        status=status,
        verified_by=verified_by,
    )
    db.add(match)
    db.flush()
    return match


def _match_rows(db: Session, opportunity_ids: list[str]) -> list[OpportunityAxisMatch]:
    return list(
        db.scalars(
            select(OpportunityAxisMatch).where(
                OpportunityAxisMatch.opportunity_id.in_(opportunity_ids)
            )
        )
    )


def _run(db: Session, organization_id: str, **kwargs):
    return asyncio.run(rederive_faculty_batch(db, organization_id, **kwargs))


def _login(email: str) -> tuple[TestClient, dict[str, str]]:
    client = TestClient(app)
    resp = client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert resp.status_code == 200, resp.text
    return client, {
        "Authorization": f"Bearer {resp.json()['access_token']}",
        # login deja la cookie de sesión: los POST mutantes necesitan CSRF.
        "X-CSRF-Protection": "1",
    }


# ── Selector ────────────────────────────────────────────────────────────────


def test_selector_skips_opportunities_with_a_confirmed_match(
    catalog: SimpleNamespace, org: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sólo se re-deriva lo que ninguna persona confirmó."""
    _enable_llm(monkeypatch)
    tag = uuid4().hex[:10]
    calls = _install_llm(monkeypatch, {"": VERDICT})
    db = Session(catalog.engine)
    try:
        fresh = _seed_opportunity(db, org.id, tag, "fresh", minutes=1)
        confirmed = _seed_opportunity(db, org.id, tag, "confirmed", minutes=2)
        rejected = _seed_opportunity(db, org.id, tag, "rejected", minutes=3)
        legacy = _seed_opportunity(db, org.id, tag, "legacy", minutes=4)

        _seed_match(db, catalog, org.id, confirmed.id, status="confirmed", verified_by="human-1")
        rejected_row = _seed_match(
            db,
            catalog,
            org.id,
            rejected.id,
            faculty_id=catalog.faculty_f1,
            status="rejected",
            verified_by="human-2",
        )
        legacy_row = _seed_match(db, catalog, org.id, legacy.id, status="suggested")
        db.commit()

        result = _run(db, org.id, limit=10)
        db.commit()

        # Las tres sin confirmar entran; la confirmada nunca se visitó.
        assert result["processed"] == 3
        assert result["matched"] == 3
        assert result["skipped"] == 0
        assert result["llm_unavailable"] is False
        assert result["done"] is True
        visited = " ".join(calls)
        assert "confirmed" not in visited
        assert all(marker in visited for marker in ("fresh", "rejected", "legacy"))

        # La confirmación humana queda intacta.
        confirmed_row = _confirmed_row(db, confirmed.id)
        assert confirmed_row.status == "confirmed"
        assert confirmed_row.verified_by == "human-1"
        assert confirmed_row.llm_score is None

        # Una fila rechazada no bloquea la re-derivación: sigue rechazada y el
        # veredicto nuevo aparece como sugerencia aparte, en otra facultad.
        db.refresh(rejected_row)
        assert rejected_row.status == "rejected"
        assert rejected_row.verified_by == "human-2"
        rejected_rows = [m.faculty_id for m in _match_rows(db, [rejected.id])]
        assert sorted(rejected_rows) == sorted([catalog.faculty_f1, catalog.faculty_f2])

        # La fila `suggested` heredada se refresca con el veredicto del LLM.
        db.refresh(legacy_row)
        assert legacy_row.llm_score == pytest.approx(0.9)
        assert legacy_row.status == "suggested"
    finally:
        db.close()


def _confirmed_row(db: Session, opportunity_id: str) -> OpportunityAxisMatch:
    row = db.scalar(
        select(OpportunityAxisMatch).where(
            OpportunityAxisMatch.opportunity_id == opportunity_id,
            OpportunityAxisMatch.status == "confirmed",
        )
    )
    assert row is not None
    return row


# ── Lotes ───────────────────────────────────────────────────────────────────


def test_batch_respects_limit_and_returns_a_cursor(
    catalog: SimpleNamespace, org: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable_llm(monkeypatch)
    tag = uuid4().hex[:10]
    calls = _install_llm(monkeypatch, {"": VERDICT})
    db = Session(catalog.engine)
    try:
        seeded = [
            _seed_opportunity(db, org.id, tag, f"opp{index}", minutes=index) for index in range(5)
        ]
        db.commit()

        result = _run(db, org.id, limit=2)
        db.commit()

        assert result["processed"] == 2
        assert result["deferred"] == 0
        assert result["done"] is False  # la ventana vino llena: puede haber más
        assert result["cursor"] is not None
        assert len(calls) == 2
        # Orden determinista (updated_at, id): las dos más antiguas.
        assert seeded[0].title in calls[0]
        assert seeded[1].title in calls[1]
        assert all(opp.title not in " ".join(calls) for opp in seeded[2:])
        # El cursor apunta a la última fila visitada.
        parsed = parse_faculty_backfill_cursor(result["cursor"])
        assert parsed is not None
        assert parsed[1] == seeded[1].id
    finally:
        db.close()


def test_batch_stops_and_writes_nothing_when_the_llm_is_unavailable(
    catalog: SimpleNamespace, org: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Proveedor caído o en cooldown: cero filas, no degradar a coseno (S5)."""
    _enable_llm(monkeypatch)
    tag = uuid4().hex[:10]
    calls = _install_llm(monkeypatch, {})  # siempre None
    db = Session(catalog.engine)
    try:
        seeded = [
            _seed_opportunity(db, org.id, tag, f"down{index}", minutes=index) for index in range(4)
        ]
        # Una sugerencia heredada que el gate por coseno habría reescrito.
        legacy_row = _seed_match(db, catalog, org.id, seeded[0].id, final_score=0.52)
        db.commit()
        before = len(_match_rows(db, [opp.id for opp in seeded]))

        result = _run(db, org.id, limit=4)
        db.commit()

        assert result["llm_unavailable"] is True
        assert result["processed"] == BACKFILL_LLM_FAILURE_LIMIT
        assert result["llm_misses"] == BACKFILL_LLM_FAILURE_LIMIT
        assert result["matched"] == 0
        assert result["skipped"] == BACKFILL_LLM_FAILURE_LIMIT
        assert result["deferred"] == len(seeded) - BACKFILL_LLM_FAILURE_LIMIT
        assert result["done"] is False
        assert len(calls) == BACKFILL_LLM_FAILURE_LIMIT

        # NINGUNA fila nueva: el fallback por coseno no se ejecutó.
        assert len(_match_rows(db, [opp.id for opp in seeded])) == before
        db.refresh(legacy_row)
        assert legacy_row.final_score == pytest.approx(0.52)
        assert legacy_row.llm_score is None
        assert legacy_row.reasons == ["cosine 0.520 >= threshold 0.52 for axis legado"]
    finally:
        db.close()


def test_second_run_continues_where_the_first_stopped(
    catalog: SimpleNamespace, org: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable_llm(monkeypatch)
    tag = uuid4().hex[:10]
    calls = _install_llm(monkeypatch, {"": VERDICT})
    db = Session(catalog.engine)
    try:
        seeded = [
            _seed_opportunity(db, org.id, tag, f"resume{index}", minutes=index)
            for index in range(4)
        ]
        db.commit()

        first = _run(db, org.id, limit=2)
        db.commit()
        second = _run(db, org.id, limit=2, after=parse_faculty_backfill_cursor(first["cursor"]))
        db.commit()
        third = _run(db, org.id, limit=2, after=parse_faculty_backfill_cursor(second["cursor"]))
        db.commit()

        assert first["processed"] == 2
        assert second["processed"] == 2
        assert third["processed"] == 0
        assert third["done"] is True
        # Cada pasada visitó convocatorias distintas: no se repite la cabeza.
        assert {opp.title for opp in seeded[0:2]} == {text.split("\n")[0] for text in calls[0:2]}
        assert {opp.title for opp in seeded[2:4]} == {text.split("\n")[0] for text in calls[2:4]}
        # Las cuatro quedaron con match; el cursor nunca se quedó atrás.
        rows = _match_rows(db, [opp.id for opp in seeded])
        assert sorted(row.opportunity_id for row in rows) == sorted(opp.id for opp in seeded)
        assert second["cursor"] != first["cursor"]
    finally:
        db.close()


def test_running_the_same_batch_twice_refreshes_instead_of_duplicating(
    catalog: SimpleNamespace, org: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable_llm(monkeypatch)
    tag = uuid4().hex[:10]
    _install_llm(monkeypatch, {"": VERDICT})
    db = Session(catalog.engine)
    try:
        seeded = [
            _seed_opportunity(db, org.id, tag, f"idem{index}", minutes=index) for index in range(2)
        ]
        db.commit()

        first = _run(db, org.id, limit=10)
        db.commit()
        first_ids = [
            (row.opportunity_id, row.faculty_id)
            for row in _match_rows(db, [opp.id for opp in seeded])
        ]
        assert first["processed"] == 2
        assert len(first_ids) == 2

        second = _run(db, org.id, limit=10)
        db.commit()
        second_ids = [
            (row.opportunity_id, row.faculty_id)
            for row in _match_rows(db, [opp.id for opp in seeded])
        ]

        assert second["processed"] == 2
        assert second["matched"] == 2
        # Mismas filas, ninguna nueva: (opportunity_id, faculty_id) no se duplica.
        assert sorted(second_ids) == sorted(first_ids)
        assert len(second_ids) == len(set(second_ids)) == 2
        count = db.scalar(
            select(func.count())
            .select_from(OpportunityAxisMatch)
            .where(OpportunityAxisMatch.opportunity_id.in_([opp.id for opp in seeded]))
        )
        assert count == 2
    finally:
        db.close()


# ── Endpoint ────────────────────────────────────────────────────────────────


def test_endpoint_requires_admin_and_returns_the_batch_summary(
    catalog: SimpleNamespace, org: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable_llm(monkeypatch)
    tag = uuid4().hex[:10]
    _install_llm(monkeypatch, {"": VERDICT})
    db = Session(catalog.engine)
    try:
        _seed_opportunity(db, org.id, tag, "api", minutes=1)
        db.commit()
    finally:
        db.close()

    admin_client, admin_headers = _login(org.admin_email)
    resp = admin_client.post(f"{ENDPOINT}?limit=5", headers=admin_headers)

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert set(body) >= {
        "processed",
        "matched",
        "skipped",
        "llm_unavailable",
        "deferred",
        "cursor",
    }
    assert body["processed"] == 1
    assert body["matched"] == 1
    assert body["llm_unavailable"] is False
    assert body["cursor"] is not None
    # Auditoría de una operación que gasta cuota de LLM.
    from app.models import AuditLog

    with Session(catalog.engine) as audit_db:
        actions = list(
            audit_db.scalars(
                select(AuditLog.action).where(
                    AuditLog.action == "rederive_faculty_matches",
                    AuditLog.organization_id == org.id,
                )
            )
        )
    assert actions == ["rederive_faculty_matches"]

    viewer_client, viewer_headers = _login(org.viewer_email)
    forbidden = viewer_client.post(f"{ENDPOINT}?limit=1", headers=viewer_headers)
    assert forbidden.status_code == 403, forbidden.text


def test_endpoint_rejects_an_unparseable_cursor(
    catalog: SimpleNamespace, org: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable_llm(monkeypatch)
    _install_llm(monkeypatch, {"": VERDICT})
    admin_client, admin_headers = _login(org.admin_email)

    resp = admin_client.post(f"{ENDPOINT}?limit=1&cursor=basura", headers=admin_headers)

    assert resp.status_code == 400, resp.text
    assert "cursor" in resp.json()["detail"]


# ── PRESERVE: el matcher por convocatoria no cambió ─────────────────────────


def test_match_opportunity_keeps_the_cosine_fallback_outside_the_backfill(
    catalog: SimpleNamespace, org: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PRESERVE: sin ``require_llm`` el camino heredado sigue igual.

    ``match_opportunity`` no cambia de firma ni de comportamiento: con el LLM
    caído vuelve al gate por coseno y escribe. Sólo el backfill apaga ese
    camino (``classify_opportunity(require_llm=True)``) para no sembrar ruido.
    """
    _enable_llm(monkeypatch)
    tag = uuid4().hex[:10]
    _install_llm(monkeypatch, {})
    db = Session(catalog.engine)
    try:
        # Cosine 1.0 contra su propio embedding: el gate tiene que pasar.
        with_embedding = _seed_opportunity(db, org.id, tag, "fallback", minutes=1)
        matched_vector = _profile_embedding(11, catalog.dimensions)
        db.add(
            OpportunityEmbedding(
                opportunity_id=with_embedding.id,
                organization_id=org.id,
                source_text="t5",
                embedding=matched_vector,
                model_version="t5-test",
            )
        )
        twin = Faculty(
            key=f"F2-twin-{tag}",
            name=f"Facultad gemela {tag}",
            slug=f"t5-fac-twin-{tag}",
        )
        db.add(twin)
        db.flush()
        db.add(
            FacultyProfile(
                faculty_id=twin.id,
                axis_id=catalog.axis_id,
                description="gemela del embedding",
                embedding=matched_vector,
                threshold=0.52,
                color="#0e7490",
                version=1,
            )
        )
        guarded = _seed_opportunity(db, org.id, tag, "guarded", minutes=2)
        db.commit()

        legacy_matches = asyncio.run(match_opportunity(db, with_embedding.id))
        db.commit()
        assert legacy_matches, "el fallback por coseno debe seguir escribiendo"
        assert all(match.llm_score is None for match in legacy_matches)
        assert any(match.faculty_id == twin.id for match in legacy_matches)

        outcome = asyncio.run(classify_opportunity(db, guarded.id, require_llm=True))
        db.commit()
        assert outcome.llm_requested is True
        assert outcome.llm_answered is False
        assert outcome.matches == []
        assert _match_rows(db, [guarded.id]) == []
    finally:
        db.close()
