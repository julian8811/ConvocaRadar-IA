"""purge_undated_opportunities.py — retire rows without a vigencia window.

Policy (2026-11-13, revisada): desde T2 las filas sin ``close_date`` se
aceptan como no verificadas. El script debe ARCHIVARLAS (no borrarlas), dejar
intactas las que tienen fecha y sus hijos, y mantener el backup JSON.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_PATH = REPO_ROOT / "scripts" / "purge_undated_opportunities.py"


def _load():
    spec = importlib.util.spec_from_file_location("purge_undated", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["purge_undated"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def db():
    from app.db.session import SessionLocal, create_all

    create_all()
    session = SessionLocal()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


def _source(db, key: str = "src-test"):
    from app.models import Source

    source = Source(
        key=key,
        name=key,
        base_url="https://example.com",
        country="Colombia",
        region="LatAm",
        source_type="html",
        category=["grants"],
        enabled=True,
    )
    db.add(source)
    db.flush()
    return source


def _opp(db, source, title: str, close_date=None):
    from app.models import Opportunity, OpportunityScore

    item = Opportunity(
        # ID único por fuente: antes alcanzaba con `opp-{title}` porque cada
        # test BORRABA la fila; ahora se archiva y debe sobrevivir al test.
        id=f"opp-{source.id}-{title}",
        source_id=source.id,
        title=title,
        slug=title,
        entity="Test Entity",
        country="Colombia",
        status="unknown" if close_date is None else "open",
        close_date=close_date,
    )
    db.add(item)
    db.flush()
    return item


def test_select_undated_only_returns_rows_without_close_date(db) -> None:
    purge = _load()
    source = _source(db)
    _opp(db, source, "sin-fecha-1")
    _opp(db, source, "sin-fecha-2")
    _opp(db, source, "con-fecha", datetime.now(UTC).replace(tzinfo=None) + timedelta(days=10))

    rows = [row for row in purge.select_undated(db) if row.source_id == source.id]

    assert sorted(row.title for row in rows) == ["sin-fecha-1", "sin-fecha-2"]


def test_backup_records_rows_and_source_breakdown(db, tmp_path: Path) -> None:
    purge = _load()
    source = _source(db)
    _opp(db, source, "sin-fecha-1")

    rows = [row for row in purge.select_undated(db) if row.source_id == source.id]
    info = purge.backup(db, rows, tmp_path / "u.json")

    payload = json.loads(Path(info["path"]).read_text(encoding="utf-8"))
    assert payload["count"] == 1
    assert payload["by_source"]["src-test"] == 1
    assert payload["opportunities"][0]["title"] == "sin-fecha-1"


def test_apply_archives_undated_and_keeps_dated(db, tmp_path: Path) -> None:
    purge = _load()
    from sqlalchemy import func, select

    from app.models import Opportunity

    source = _source(db)
    undated = _opp(db, source, "sin-fecha-1")
    dated = _opp(db, source, "con-fecha", datetime.now(UTC).replace(tzinfo=None) + timedelta(days=10))

    # Scope to this test's rows: the suite shares one SQLite database and
    # other tests also leave undated opportunities behind.
    rows = [row for row in purge.select_undated(db) if row.source_id == source.id]
    purge.backup(db, rows, tmp_path / "u.json")
    archived = purge.apply(db, rows)

    assert archived["opportunities"] == 1
    # Nada se borra: la fila sigue, marcada como archivada.
    again = db.get(Opportunity, undated.id)
    assert again is not None
    assert again.status == "archived"
    assert again.archived_at is not None
    # La que tiene fecha no se toca.
    kept = db.get(Opportunity, dated.id)
    assert kept is not None and kept.status != "archived"
    assert (
        db.scalar(
            select(func.count())
            .select_from(Opportunity)
            .where(Opportunity.source_id == source.id)
        )
        == 2
    )


def test_children_survive_archiving(db, tmp_path: Path) -> None:
    purge = _load()
    from sqlalchemy import func, select

    from app.models import OpportunityScore, Organization

    source = _source(db)
    org = Organization(name="Purge Undated Org", slug="purge-undated-org")
    db.add(org)
    db.flush()
    item = _opp(db, source, "sin-fecha-1")
    db.add(
        OpportunityScore(
            opportunity_id=item.id,
            organization_id=org.id,
            score=0.4,
            priority="media",
        )
    )
    db.flush()

    rows = [row for row in purge.select_undated(db) if row.source_id == source.id]
    purge.backup(db, rows, tmp_path / "u.json")
    deleted = purge.apply(db, rows)

    assert deleted["opportunities"] == 1
    # Los hijos sobreviven al archivado (retención, no borrado).
    assert (
        db.scalar(
            select(func.count())
            .select_from(OpportunityScore)
            .where(OpportunityScore.opportunity_id == item.id)
        )
        == 1
    )
