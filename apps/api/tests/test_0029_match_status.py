"""T1 (S2/S4): columna ``status`` en ``opportunity_axis_matches``.

Un match nace como ``suggested``; sólo ``confirmed`` cuenta como
clasificación para los consumidores. Los 2.331 matches existentes en
producción son sugerencias no verificadas (L3/L5), así que la migración
los backfillea a ``suggested``; ``verified_by`` sigue siendo el rastro de
auditoría de quién confirmó y no se toca.

RED: la revisión ``0029_opportunity_match_status`` no existe y la tabla
no tiene columna ``status``.
GREEN: upgrade crea la columna NOT NULL con server default ``suggested``,
backfillea las filas existentes, downgrade la elimina y el roundtrip
conserva las filas.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

REVISION = "0029_opportunity_match_status"
DOWN_REVISION = "0028_institutional_intelligence_suite"


# Forma exacta de la tabla tal como la crea 0015_faculty_match (pre-0029):
# sin ``status``. Se declara a mano porque el modelo de la app ya incluye
# la columna nueva y la cadena completa no corre en SQLite (0002_role_enum
# usa sintaxis exclusiva de PostgreSQL).
class Pre0029Base(DeclarativeBase):
    pass


class Pre0029Match(Pre0029Base):
    __tablename__ = "opportunity_axis_matches"

    id: Mapped[str] = mapped_column(sa.String(), primary_key=True)
    organization_id: Mapped[str] = mapped_column(sa.String())
    opportunity_id: Mapped[str] = mapped_column(sa.String())
    faculty_id: Mapped[str] = mapped_column(sa.String())
    axis_id: Mapped[str] = mapped_column(sa.String())
    embedding_score: Mapped[float] = mapped_column(sa.Float(), server_default="0")
    llm_score: Mapped[float | None] = mapped_column(sa.Float(), nullable=True)
    final_score: Mapped[float] = mapped_column(sa.Float(), server_default="0")
    reasons: Mapped[Any] = mapped_column(sa.JSON())
    verified_by: Mapped[str | None] = mapped_column(sa.String(), nullable=True)
    created_at: Mapped[Any] = mapped_column(
        sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP")
    )
    __table_args__ = (
        sa.UniqueConstraint(
            "organization_id", "opportunity_id", "faculty_id", name="uq_org_opp_faculty"
        ),
    )


# (id, opportunity_id, faculty_id, verificado a mano o no)
PRE_0029_ROWS = [
    ("match-1", "opp-1", "fac-1", None),
    ("match-2", "opp-2", "fac-2", "user-42"),
]


def _api_dir() -> Path:
    return Path(__file__).resolve().parents[1]


def _cfg() -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(_api_dir() / "migrations"))
    return cfg


def _engine(db_path: Path) -> sa.Engine:
    return sa.create_engine(f"sqlite:///{db_path}")


def _columns(db_path: Path) -> dict[str, dict]:
    engine = _engine(db_path)
    try:
        reflected = sa.inspect(engine).get_columns("opportunity_axis_matches")
    finally:
        engine.dispose()
    return {str(column["name"]): dict(column) for column in reflected}


def _statuses(db_path: Path) -> list[str]:
    """Status de todos los matches, ordenados por id (vía modelo de la app)."""
    from app.models import OpportunityAxisMatch

    engine = _engine(db_path)
    try:
        with Session(engine) as session:
            return list(
                session.scalars(
                    sa.select(OpportunityAxisMatch.status).order_by(OpportunityAxisMatch.id)
                ).all()
            )
    finally:
        engine.dispose()


@pytest.fixture
def pre_0029_db(monkeypatch, tmp_path) -> Path:
    """SQLite desechable con la tabla pre-0029 y dos filas, stamp en 0028."""
    db_path = tmp_path / "match_status_0029.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")
    from app.core.config import get_settings

    get_settings.cache_clear()

    engine = _engine(db_path)
    try:
        Pre0029Base.metadata.create_all(engine)
        with Session(engine) as session:
            session.add_all(
                [
                    Pre0029Match(
                        id=match_id,
                        organization_id="org-1",
                        opportunity_id=opp_id,
                        faculty_id=faculty_id,
                        axis_id="axis-1",
                        reasons=[],
                        verified_by=verified_by,
                    )
                    for match_id, opp_id, faculty_id, verified_by in PRE_0029_ROWS
                ]
            )
            session.commit()
    finally:
        engine.dispose()

    command.stamp(_cfg(), DOWN_REVISION)
    return db_path


def test_0029_is_the_single_head_hanging_from_0028() -> None:
    script = ScriptDirectory(str(_api_dir() / "migrations"))
    rev = script.get_revision(REVISION)
    assert rev is not None, f"{REVISION} no registrada en la cadena alembic"
    assert rev.down_revision == DOWN_REVISION
    assert script.get_heads() == [REVISION]


def test_0029_upgrade_adds_non_null_status_defaulting_to_suggested(pre_0029_db: Path) -> None:
    command.upgrade(_cfg(), REVISION)

    column = _columns(pre_0029_db)["status"]
    assert column["nullable"] is False
    assert "suggested" in str(column["default"])


def test_0029_upgrade_backfills_existing_rows_to_suggested(pre_0029_db: Path) -> None:
    command.upgrade(_cfg(), REVISION)

    assert _statuses(pre_0029_db) == ["suggested", "suggested"]


def test_0029_keeps_verified_by_audit_trail(pre_0029_db: Path) -> None:
    command.upgrade(_cfg(), REVISION)

    from app.models import OpportunityAxisMatch

    engine = _engine(pre_0029_db)
    try:
        with Session(engine) as session:
            verified = {
                match.id: match.verified_by
                for match in session.scalars(sa.select(OpportunityAxisMatch)).all()
            }
    finally:
        engine.dispose()
    assert verified == {"match-1": None, "match-2": "user-42"}


def test_0029_downgrade_drops_status_and_keeps_rows(pre_0029_db: Path) -> None:
    cfg = _cfg()
    command.upgrade(cfg, REVISION)
    command.downgrade(cfg, DOWN_REVISION)

    assert "status" not in _columns(pre_0029_db)
    engine = _engine(pre_0029_db)
    try:
        with Session(engine) as session:
            ids = list(session.scalars(sa.select(Pre0029Match.id)).all())
    finally:
        engine.dispose()
    assert sorted(ids) == ["match-1", "match-2"]


def test_0029_roundtrip_upgrade_downgrade_upgrade(pre_0029_db: Path) -> None:
    cfg = _cfg()
    command.upgrade(cfg, REVISION)
    command.downgrade(cfg, DOWN_REVISION)
    command.upgrade(cfg, REVISION)

    assert _columns(pre_0029_db)["status"]["nullable"] is False
    assert _statuses(pre_0029_db) == ["suggested", "suggested"]


def test_orm_model_exposes_status_with_suggested_default() -> None:
    from app.models import OpportunityAxisMatch

    column = OpportunityAxisMatch.__table__.c.status
    assert column.nullable is False
    assert str(column.type) == "VARCHAR"
    assert column.default is not None and column.default.arg == "suggested"
    assert column.server_default is not None
    assert "suggested" in str(column.server_default.arg)
