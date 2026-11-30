"""T3 (S1/S4): sólo un match ``confirmed`` puede disparar un efecto.

Specs: S1 (los mails y boletines semanales sólo salen con matches
confirmados) y S4 (un match nace ``suggested``; sólo ``confirmed`` cuenta
como clasificación para cualquier consumidor que actúe sobre él).

RED (antes del cambio): un match en estado ``suggested`` bastaba para que
``faculty_match_task`` creara un ``Alert``, para que
``run_weekly_faculty_bulletins`` y ``create_faculty_bulletin`` armaran un
boletín, y para que ``_matched_faculty_names`` pusiera el nombre de la
facultad en la entrada de ``evaluate_eligibility`` /
``generate_executive_brief`` (subía el score del veredicto Go/No-Go).

Cada test hace las dos mitades del mismo escenario sobre la MISMA fila:
primero como sugerencia (no debe haber efecto) y luego confirmada (debe
aparecer). El módulo usa una base SQLite desechable en ``tmp_path`` para no
poisonear el estado compartido que otras suites del mismo proceso leen.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.db.session import Base
from app.models import (
    Alert,
    Faculty,
    FacultyProfile,
    InstitutionalAxis,
    Opportunity,
    OpportunityAxisMatch,
    OpportunityStatus,
    Organization,
    Report,
    User,
)


@pytest.fixture()
def db(tmp_path):
    """Base SQLite desechable (fuera del worktree) con el esquema completo."""
    engine = create_engine(
        f"sqlite:///{tmp_path / 'match-consumers.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    session = Session(engine)
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture()
def world(db):
    """Una organización, una facultad, una convocatoria y UN match ``suggested``."""
    org = Organization(
        name="Universidad Consumidores",
        slug="consumers-test",
        type="university",
        country="Colombia",
    )
    faculty = Faculty(
        key="consumers-fac",
        name="Facultad de Ingeniería",
        slug="consumers-fac",
    )
    axis = InstitutionalAxis(key="consumers-axis", label="Eje de prueba")
    db.add_all([org, faculty, axis])
    db.flush()
    db.add(FacultyProfile(faculty_id=faculty.id, axis_id=axis.id, threshold=0.3))
    opp = Opportunity(
        organization_id=org.id,
        title="Convocatoria de prueba para consumidores de matches",
        slug="consumers-opp",
        entity="MinCiencias",
        country="Colombia",
        status=OpportunityStatus.open.value,
        official_url="https://example.org/convocatoria-consumers",
    )
    db.add(opp)
    db.flush()
    match = OpportunityAxisMatch(
        organization_id=org.id,
        opportunity_id=opp.id,
        faculty_id=faculty.id,
        axis_id=axis.id,
        embedding_score=0.55,
        llm_score=None,
        final_score=0.9,
        reasons=["fixture"],
        status="suggested",
    )
    db.add(match)
    db.flush()
    return SimpleNamespace(org=org, faculty=faculty, axis=axis, opp=opp, match=match)


def _admin(db, org) -> User:
    user = User(
        email="consumers-admin@convocaradar.test",
        name="Consumers Admin",
        password_hash="x",
        organization_id=org.id,
        role="admin",
    )
    db.add(user)
    db.flush()
    return user


def _run_worker(db, opportunity_id: str) -> dict:
    """Ejecuta la generación de alertas del worker sin re-correr el matcher."""
    from app.worker import faculty_match_task

    with patch("app.services.matching.match_batch", new=AsyncMock(return_value={"matches": 0})):
        return asyncio.run(faculty_match_task(db, [opportunity_id]))


# ── 1. app/worker.py: faculty_match alerts ───────────────────────────────────


def test_worker_alert_requires_confirmed_match(db, world):
    result = _run_worker(db, world.opp.id)
    assert result["processed"] == 1
    # Una sugerencia no es clasificación: no hay alerta.
    assert list(db.scalars(select(Alert))) == []
    assert result["alerts_created"] == 0

    world.match.status = "confirmed"
    db.flush()

    confirmed = _run_worker(db, world.opp.id)
    alerts = list(db.scalars(select(Alert)))
    assert len(alerts) == 1
    assert confirmed["alerts_created"] == 1
    assert alerts[0].alert_type == "faculty_match"
    assert alerts[0].faculty_id == world.faculty.id
    assert alerts[0].opportunity_id == world.opp.id


# ── 2. app/services/alerts.py: boletines semanales ───────────────────────────


def test_weekly_bulletin_requires_confirmed_match(db, world):
    from app.services.alerts import run_weekly_faculty_bulletins

    assert run_weekly_faculty_bulletins(db, world.org.id, limit=5) == []
    assert list(db.scalars(select(Report))) == []
    assert list(db.scalars(select(Alert))) == []

    world.match.status = "confirmed"
    db.flush()

    generated = run_weekly_faculty_bulletins(db, world.org.id, limit=5)
    assert len(generated) == 1
    assert generated[0]["faculty_id"] == world.faculty.id
    assert generated[0]["count"] == 1


# ── 3. app/api/v1/reports.py: boletín bajo demanda ───────────────────────────


def test_faculty_bulletin_endpoint_requires_confirmed_match(db, world):
    from app.api.v1.reports import create_faculty_bulletin
    from app.schemas import FacultyBulletinRequest

    user = _admin(db, world.org)

    suggested = create_faculty_bulletin(
        FacultyBulletinRequest(faculty_id=world.faculty.id), world.org, user, db
    )
    assert suggested.opportunity_count == 0

    world.match.status = "confirmed"
    db.flush()

    confirmed = create_faculty_bulletin(
        FacultyBulletinRequest(faculty_id=world.faculty.id), world.org, user, db
    )
    assert confirmed.opportunity_count == 1


# ── 4. app/api/v1/decision_ai.py: entrada de elegibilidad y brief ────────────


def test_eligibility_faculty_names_require_confirmed_match(db, world):
    from app.api.v1.decision_ai import _matched_faculty_names
    from app.services.decision_ai import evaluate_eligibility

    assert _matched_faculty_names(db, world.opp.id, world.org.id) == []
    suggested_verdict = evaluate_eligibility(
        world.opp, None, _matched_faculty_names(db, world.opp.id, world.org.id)
    )
    assert suggested_verdict["matched_strengths"] == []

    world.match.status = "confirmed"
    db.flush()

    names = _matched_faculty_names(db, world.opp.id, world.org.id)
    assert names == [world.faculty.name]
    assert evaluate_eligibility(world.opp, None, names)["matched_strengths"] == [world.faculty.name]


def test_eligibility_and_brief_accept_empty_faculty_list(world):
    """Sin ningún match confirmado la lista queda vacía y nada explota."""
    from app.services.decision_ai import evaluate_eligibility, generate_executive_brief

    eligibility = evaluate_eligibility(world.opp, None, [])
    assert eligibility["matched_strengths"] == []
    assert eligibility["verdict"] in {"go", "conditional", "no_go"}

    markdown, md_type = generate_executive_brief(
        world.opp, world.org, eligibility, [], [], fmt="md"
    )
    assert "Facultades" in markdown
    assert md_type.startswith("text/")

    html, html_type = generate_executive_brief(
        world.opp, world.org, eligibility, [], [], fmt="html"
    )
    assert world.opp.title in html
    assert html_type.startswith("text/html")
