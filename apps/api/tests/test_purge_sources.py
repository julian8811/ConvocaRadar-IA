"""purge_sources.py — source removal policy (2026-11-12).

``sources`` may only hold platforms/pages that publish convocatorias. This
script removes the rest, but only after writing every affected row to a JSON
backup, and it must not touch any other source's data.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_PATH = REPO_ROOT / "scripts" / "purge_sources.py"


def _load():
    spec = importlib.util.spec_from_file_location("purge_sources", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["purge_sources"] = module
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


def _source(db, key: str):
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


def _opportunity(db, source, title: str):
    from app.models import Opportunity, OpportunityScore, Organization

    org = db.query(Organization).filter(Organization.slug == "purge-test-org").first()
    if org is None:
        org = Organization(name="Purge Test Org", slug="purge-test-org")
        db.add(org)
        db.flush()

    item = Opportunity(
        id=f"opp-{title}",
        source_id=source.id,
        title=title,
        slug=title,
        entity="Test Entity",
        country="Colombia",
        status="unknown",
    )
    db.add(item)
    db.flush()
    db.add(
        OpportunityScore(
            opportunity_id=item.id,
            organization_id=org.id,
            score=0.5,
            priority="media",
        )
    )
    db.flush()
    return item


def test_plan_lists_only_the_requested_sources(db) -> None:
    purge = _load()
    target = _source(db, "news-portal")
    control = _source(db, "real-calls")
    _opportunity(db, target, "news-1")
    _opportunity(db, target, "news-2")
    _opportunity(db, control, "call-1")

    sources, counts = purge.plan(db, ["news-portal"])

    assert [s.key for s in sources] == ["news-portal"]
    assert counts == {
        "sources": 1,
        "opportunities": 2,
        "source_runs": 0,
        "tasks_unlinked": 0,
    }
    assert control.id is not None


def test_unknown_key_aborts_before_any_write(db) -> None:
    purge = _load()
    _source(db, "keep-me")

    with pytest.raises(SystemExit):
        purge.plan(db, ["keep-me", "does-not-exist"])


def test_backup_captures_rows_before_delete(db, tmp_path: Path) -> None:
    purge = _load()
    target = _source(db, "news-portal")
    _opportunity(db, target, "news-1")

    sources, _ = purge.plan(db, ["news-portal"])
    info = purge.backup(db, sources, tmp_path / "backup.json")

    payload = json.loads(Path(info["path"]).read_text(encoding="utf-8"))
    assert payload["sources"][0]["key"] == "news-portal"
    assert [row["title"] for row in payload["opportunities"]] == ["news-1"]
    assert info["opportunities"] == 1


def test_apply_deletes_target_and_children_but_keeps_control(db, tmp_path: Path) -> None:
    purge = _load()
    from sqlalchemy import func, select

    from app.models import Opportunity, OpportunityScore, Source

    target = _source(db, "news-portal")
    control = _source(db, "real-calls")
    _opportunity(db, target, "news-1")
    kept = _opportunity(db, control, "call-1")

    sources, _ = purge.plan(db, ["news-portal"])
    info = purge.backup(db, sources, tmp_path / "backup.json")
    deleted = purge.apply(db, sources, list(info["opportunity_ids"]), list(info["run_ids"]))

    assert deleted["sources"] == 1
    assert deleted["opportunities"] == 1
    assert deleted["opportunity_scores"] == 1
    assert db.scalar(select(func.count()).select_from(Source).where(Source.key == "news-portal")) == 0
    assert db.scalar(select(func.count()).select_from(Source).where(Source.key == "real-calls")) == 1
    assert db.get(Opportunity, kept.id) is not None
    assert (
        db.scalar(
            select(func.count())
            .select_from(OpportunityScore)
            .where(OpportunityScore.opportunity_id == kept.id)
        )
        == 1
    )


def test_task_history_survives_without_link(db, tmp_path: Path) -> None:
    """``tasks.source_run_id`` is a NO ACTION FK: the run cannot be deleted
    while a task points at it. Operator history must be preserved (the link is
    nullable) instead of failing the whole purge — production hit exactly this.
    """
    purge = _load()
    from sqlalchemy import select

    from app.models import SourceRun, Task

    target = _source(db, "news-portal")
    _opportunity(db, target, "news-1")
    run = SourceRun(source_id=target.id, status="success")
    db.add(run)
    db.flush()
    task = Task(source_run_id=run.id, task_type="scrape_review")
    db.add(task)
    db.flush()

    sources, counts = purge.plan(db, ["news-portal"])
    assert counts["tasks_unlinked"] == 1

    info = purge.backup(db, sources, tmp_path / "backup.json")
    deleted = purge.apply(db, sources, list(info["opportunity_ids"]), list(info["run_ids"]))

    assert deleted["tasks_unlinked"] == 1
    assert deleted["source_runs"] == 1
    surviving = db.scalars(select(Task).where(Task.id == task.id)).first()
    assert surviving is not None, "task history must not be deleted"
    assert surviving.source_run_id is None
