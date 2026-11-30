"""T4 (S4): una persona confirma o rechaza una sugerencia de facultad.

Spec S4: un match nace ``suggested`` y sólo ``confirmed`` cuenta como
clasificación. Ese estado sólo cambia con una decisión humana, así que la API
expone ``POST /opportunities/{id}/matches/{match_id}/confirm|reject``.

RED (antes del cambio): las dos rutas no existen (404 de FastAPI), el match
sigue en ``suggested`` y ``verified_by`` queda en ``None``; ``GET
/opportunities/{id}/matches`` no devuelve ``status``, así que la UI no puede
etiquetar una sugerencia ni ofrecer las acciones.

El módulo monta su propia base SQLite en ``tmp_path_factory`` y la inyecta con
``app.dependency_overrides[get_db]``: las organizaciones, facultades y ejes de
estas pruebas NO deben caer en la base compartida que el resto de la suite del
mismo proceso lee (``test_opportunities_faculty_filter`` afirma conteos exactos
de 4 facultades y 6 ejes, y ese acoplamiento ya rompió CI una vez).
"""

from __future__ import annotations

from collections.abc import Generator
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, select
from sqlalchemy.orm import Session

from app.core.security import hash_password
from app.db.session import Base, get_db
from app.main import app
from app.models import (
    AuditLog,
    Faculty,
    InstitutionalAxis,
    Opportunity,
    OpportunityAxisMatch,
    OpportunityStatus,
    Organization,
    Role,
    User,
)

PASSWORD = "ConvocaRadarLocal123!"
CONFIRM_AUDIT = "confirm_faculty_match"
REJECT_AUDIT = "reject_faculty_match"

# Nombre de cada match de prueba, uno por escenario: cada test toca sólo el suyo.
MATCH_NAMES = ("confirm", "reject", "mind_change", "idempotent", "listed", "tenant", "mismatch")


@pytest.fixture(scope="module")
def engine(tmp_path_factory: pytest.TempPathFactory) -> Generator[Engine, None, None]:
    """Base SQLite desechable del módulo (en tmp, fuera del worktree)."""
    db_dir = tmp_path_factory.mktemp("t4-confirm-api")
    eng = create_engine(
        f"sqlite:///{db_dir / 'match-confirm.db'}",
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


@pytest.fixture(scope="module")
def world(engine: Engine, isolated_app: None) -> SimpleNamespace:
    """Dos organizaciones con su admin, su convocatoria y 7 matches ``suggested``."""
    tag = uuid4().hex[:10]
    db = Session(engine)
    try:
        org_a = Organization(
            name=f"Universidad Confirmadora {tag}",
            slug=f"t4-confirm-a-{tag}",
            type="university",
            country="Colombia",
        )
        org_b = Organization(
            name=f"Universidad Ajena {tag}",
            slug=f"t4-confirm-b-{tag}",
            type="university",
            country="Colombia",
        )
        db.add_all([org_a, org_b])
        db.flush()
        admin_a = User(
            email=f"t4-admin-a-{tag}@convocaradar.io",
            name="Admin Confirmador",
            password_hash=hash_password(PASSWORD),
            role=Role.admin.value,
            organization_id=org_a.id,
        )
        admin_b = User(
            email=f"t4-admin-b-{tag}@convocaradar.io",
            name="Admin Ajeno",
            password_hash=hash_password(PASSWORD),
            role=Role.admin.value,
            organization_id=org_b.id,
        )
        axis = InstitutionalAxis(key=f"t4-axis-{tag}", label="Eje de prueba T4")
        db.add_all([admin_a, admin_b, axis])
        db.flush()

        def _opp(org_id: str, name: str) -> Opportunity:
            return Opportunity(
                organization_id=org_id,
                title=f"Convocatoria de investigación aplicada en ingeniería y salud {name}",
                slug=f"t4-opp-{name}-{tag}",
                entity="MinCiencias",
                country="Colombia",
                status=OpportunityStatus.open.value,
                categories=["investigacion"],
                topics=["salud"],
                summary=(
                    "Apoyo a proyectos de investigación aplicada para grupos de "
                    "universidades colombianas."
                ),
            )

        opp_a = _opp(org_a.id, "a")
        other_opp_a = _opp(org_a.id, "a2")
        opp_b = _opp(org_b.id, "b")
        db.add_all([opp_a, other_opp_a, opp_b])
        db.flush()

        matches: dict[str, str] = {}
        for name in MATCH_NAMES:
            faculty = Faculty(
                key=f"t4-fac-{name}-{tag}",
                name=f"Facultad de Ingeniería {name}",
                slug=f"t4-fac-{name}-{tag}",
            )
            db.add(faculty)
            db.flush()
            match = OpportunityAxisMatch(
                organization_id=org_a.id,
                opportunity_id=opp_a.id,
                faculty_id=faculty.id,
                axis_id=axis.id,
                embedding_score=0.55,
                llm_score=None,
                # ``listed`` con score menor para fijar el orden descendente
                # que ya tenía el listado de matches.
                final_score=0.75 if name == "listed" else 0.9,
                reasons=["fixture T4"],
                status="suggested",
            )
            db.add(match)
            db.flush()
            matches[name] = match.id
        db.commit()

        ids = SimpleNamespace(
            engine=engine,
            opp_a=opp_a.id,
            other_opp_a=other_opp_a.id,
            opp_b=opp_b.id,
            admin_a_id=admin_a.id,
            admin_a_email=admin_a.email,
            admin_b_email=admin_b.email,
            matches=matches,
        )
    finally:
        db.close()
    return ids


def _login(email: str) -> tuple[TestClient, dict[str, str]]:
    client = TestClient(app)
    resp = client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert resp.status_code == 200, resp.text
    return client, {
        "Authorization": f"Bearer {resp.json()['access_token']}",
        # login deja la cookie de sesión en el cliente: los POST mutantes
        # necesitan el header CSRF (mismo patrón que las suites vecinas).
        "X-CSRF-Protection": "1",
    }


@pytest.fixture(scope="module")
def clients(world: SimpleNamespace) -> SimpleNamespace:
    client_a, headers_a = _login(world.admin_a_email)
    client_b, headers_b = _login(world.admin_b_email)
    return SimpleNamespace(a=client_a, ha=headers_a, b=client_b, hb=headers_b)


def _match_state(world: SimpleNamespace, match_id: str) -> tuple[str, str | None]:
    with Session(world.engine) as db:
        row = db.get(OpportunityAxisMatch, match_id)
        assert row is not None, f"match {match_id} disappeared"
        return row.status, row.verified_by


def _audit_actions(world: SimpleNamespace, match_id: str) -> list[str]:
    with Session(world.engine) as db:
        return list(
            db.scalars(
                select(AuditLog.action)
                .where(AuditLog.resource_id == match_id)
                .order_by(AuditLog.created_at, AuditLog.id)
            ).all()
        )


def _decide_url(opportunity_id: str, match_id: str, action: str) -> str:
    return f"/api/v1/opportunities/{opportunity_id}/matches/{match_id}/{action}"


def test_confirm_marks_match_confirmed_and_records_verified_by(
    world: SimpleNamespace, clients: SimpleNamespace
) -> None:
    match_id = world.matches["confirm"]
    resp = clients.a.post(_decide_url(world.opp_a, match_id, "confirm"), headers=clients.ha)

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["id"] == match_id
    assert body["status"] == "confirmed"
    assert body["verified_by"] == world.admin_a_id
    # Los scores y la procedencia siguen intactos: confirmar no re-calcula nada.
    assert body["embedding_score"] == pytest.approx(0.55)
    assert body["final_score"] == pytest.approx(0.9)
    assert body["llm_score"] is None

    assert _match_state(world, match_id) == ("confirmed", world.admin_a_id)
    assert _audit_actions(world, match_id) == [CONFIRM_AUDIT]


def test_reject_marks_match_rejected(world: SimpleNamespace, clients: SimpleNamespace) -> None:
    match_id = world.matches["reject"]
    resp = clients.a.post(_decide_url(world.opp_a, match_id, "reject"), headers=clients.ha)

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["id"] == match_id
    assert body["status"] == "rejected"
    assert body["verified_by"] == world.admin_a_id

    assert _match_state(world, match_id) == ("rejected", world.admin_a_id)
    assert _audit_actions(world, match_id) == [REJECT_AUDIT]


def test_reject_of_a_confirmed_match_moves_it_to_rejected(
    world: SimpleNamespace, clients: SimpleNamespace
) -> None:
    """Una persona puede cambiar de opinión: confirmado → rechazado."""
    match_id = world.matches["mind_change"]
    first = clients.a.post(_decide_url(world.opp_a, match_id, "confirm"), headers=clients.ha)
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "confirmed"

    second = clients.a.post(_decide_url(world.opp_a, match_id, "reject"), headers=clients.ha)
    assert second.status_code == 200, second.text
    assert second.json()["status"] == "rejected"
    assert second.json()["verified_by"] == world.admin_a_id

    assert _match_state(world, match_id) == ("rejected", world.admin_a_id)
    # Ambas decisiones quedan auditadas; el orden no es contrato porque
    # ``created_at`` tiene resolución de segundos y las dos filas caen en el
    # mismo segundo.
    assert sorted(_audit_actions(world, match_id)) == sorted([CONFIRM_AUDIT, REJECT_AUDIT])


def test_confirming_twice_is_idempotent(world: SimpleNamespace, clients: SimpleNamespace) -> None:
    match_id = world.matches["idempotent"]
    first = clients.a.post(_decide_url(world.opp_a, match_id, "confirm"), headers=clients.ha)
    assert first.status_code == 200, first.text
    second = clients.a.post(_decide_url(world.opp_a, match_id, "confirm"), headers=clients.ha)

    assert second.status_code == 200, second.text
    assert second.json() == first.json()
    assert _match_state(world, match_id) == ("confirmed", world.admin_a_id)
    # El segundo POST es un no-op: no duplica la entrada de auditoría.
    assert _audit_actions(world, match_id) == [CONFIRM_AUDIT]


def test_matches_endpoint_exposes_status(world: SimpleNamespace, clients: SimpleNamespace) -> None:
    match_id = world.matches["listed"]
    resp = clients.a.get(f"/api/v1/opportunities/{world.opp_a}/matches", headers=clients.ha)

    assert resp.status_code == 200, resp.text
    listed = {item["id"]: item for item in resp.json()}
    assert match_id in listed
    item = listed[match_id]
    assert item["status"] == "suggested"
    # La UI sigue teniendo la procedencia y los scores para etiquetar.
    assert item["verified_by"] is None
    assert item["embedding_score"] == pytest.approx(0.55)
    assert item["final_score"] == pytest.approx(0.75)


def test_matches_list_keeps_its_pre_existing_shape(
    world: SimpleNamespace, clients: SimpleNamespace
) -> None:
    """PRESERVE: agregar ``status`` no cambia nada más del listado de matches."""
    match_id = world.matches["listed"]
    resp = clients.a.get(f"/api/v1/opportunities/{world.opp_a}/matches", headers=clients.ha)

    assert resp.status_code == 200, resp.text
    items = resp.json()
    assert [item["id"] for item in items][-1] == match_id  # orden por final_score desc
    item = next(entry for entry in items if entry["id"] == match_id)
    assert item["opportunity_id"] == world.opp_a
    assert item["faculty_key"].startswith("t4-fac-listed-")
    assert item["faculty_name"] == "Facultad de Ingeniería listed"
    assert item["faculty_color"] == "#0e7490"
    assert item["axis_key"].startswith("t4-axis-")
    assert item["axis_label"] == "Eje de prueba T4"
    assert item["embedding_score"] == pytest.approx(0.55)
    assert item["llm_score"] is None
    assert item["final_score"] == pytest.approx(0.75)
    assert item["reasons"] == ["fixture T4"]


def test_compare_endpoint_still_returns_matches(
    world: SimpleNamespace, clients: SimpleNamespace
) -> None:
    """PRESERVE: ``/opportunities/compare`` sigue listando los matches del opp."""
    match_id = world.matches["listed"]
    resp = clients.a.get(f"/api/v1/opportunities/compare?ids={world.opp_a}", headers=clients.ha)

    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert len(payload) == 1
    assert payload[0]["opportunity"]["id"] == world.opp_a
    matches = {entry["id"]: entry for entry in payload[0]["matches"]}
    assert match_id in matches
    assert matches[match_id]["final_score"] == pytest.approx(0.75)
    assert matches[match_id]["status"] == "suggested"


def test_match_from_another_organization_is_404(
    world: SimpleNamespace, clients: SimpleNamespace
) -> None:
    """Un match de otra organización no se puede tocar: 404, nunca 403."""
    match_id = world.matches["tenant"]
    # La convocatoria es de la organización B, el match de la organización A:
    # un 403 delataría que ese match existe en otro tenant.
    path = _decide_url(world.opp_b, match_id, "confirm")
    leaked = clients.b.post(path, headers=clients.hb)
    made_up = clients.b.post(
        _decide_url(world.opp_b, f"does-not-exist-{uuid4().hex}", "confirm"),
        headers=clients.hb,
    )

    assert leaked.status_code == 404, leaked.text
    assert leaked.json() == made_up.json() == {"detail": "Match not found"}
    assert _match_state(world, match_id) == ("suggested", None)
    assert _audit_actions(world, match_id) == []


def test_reject_of_a_match_from_another_organization_is_404(
    world: SimpleNamespace, clients: SimpleNamespace
) -> None:
    match_id = world.matches["tenant"]
    resp = clients.b.post(_decide_url(world.opp_b, match_id, "reject"), headers=clients.hb)

    assert resp.status_code == 404, resp.text
    assert resp.json() == {"detail": "Match not found"}
    assert _match_state(world, match_id) == ("suggested", None)


def test_match_of_another_opportunity_is_404(
    world: SimpleNamespace, clients: SimpleNamespace
) -> None:
    """El match debe pertenecer a la convocatoria de la ruta, no sólo a la org."""
    match_id = world.matches["mismatch"]
    resp = clients.a.post(_decide_url(world.other_opp_a, match_id, "confirm"), headers=clients.ha)

    assert resp.status_code == 404, resp.text
    assert resp.json() == {"detail": "Match not found"}
    assert _match_state(world, match_id) == ("suggested", None)


def test_unknown_match_id_is_404(world: SimpleNamespace, clients: SimpleNamespace) -> None:
    match_id = f"does-not-exist-{uuid4().hex}"
    for action in ("confirm", "reject"):
        resp = clients.a.post(_decide_url(world.opp_a, match_id, action), headers=clients.ha)
        assert resp.status_code == 404, resp.text
        assert resp.json() == {"detail": "Match not found"}


def test_unknown_opportunity_id_is_404(world: SimpleNamespace, clients: SimpleNamespace) -> None:
    resp = clients.a.post(
        _decide_url(f"does-not-exist-{uuid4().hex}", world.matches["confirm"], "confirm"),
        headers=clients.ha,
    )

    assert resp.status_code == 404, resp.text
    assert resp.json() == {"detail": "Opportunity not found"}
