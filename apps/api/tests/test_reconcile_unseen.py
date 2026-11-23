"""Row reconciliation: a call its source stopped listing is archived, not kept.

Prod evidence (2026-11-23): 41 SDDE rows stayed active forever because they
left the listing without a `close_date`; nothing ever revisits them. The rule:
after three consecutive *successful* runs in which the source did not see the
row, archive it. Skipped and failed runs never count, and a row whose own
`close_date` is still in the future stays open.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.db.session import SessionLocal, create_all
from app.models import Opportunity, OpportunityStatus, Organization, Source, SourceRun
from app.scraper.reconcile import archive_unseen_opportunities

NOW = datetime(2026, 11, 23, 12, 0, 0)


def _seed_source(db, slug: str) -> tuple[Organization, Source]:
    org = Organization(slug=slug, name=slug, type="university", country="Colombia")
    db.add(org)
    db.flush()
    source = Source(
        organization_id=org.id,
        key=f"{slug}-key",
        name=slug,
        base_url="https://example.org/calls",
        country="Colombia",
        region="LatAm",
        source_type="html",
        allowed_domains=["example.org"],
        scraping_frequency="daily",
        enabled=True,
    )
    db.add(source)
    db.flush()
    return org, source


def _run(db, source: Source, *, finished_at: datetime, status: str = "success", found: int = 5):
    run = SourceRun(
        source_id=source.id,
        status=status,
        started_at=finished_at - timedelta(minutes=5),
        finished_at=finished_at,
        items_found=found,
    )
    db.add(run)
    db.flush()
    return run


def _opp(
    db,
    source: Source,
    org: Organization,
    *,
    title: str,
    last_seen_at: datetime,
    close_date: datetime | None = None,
    archived_at: datetime | None = None,
) -> Opportunity:
    opp = Opportunity(
        organization_id=org.id,
        source_id=source.id,
        title=title,
        slug=title.lower().replace(" ", "-"),
        entity="Entity",
        country="Colombia",
        description="",
        summary="",
        raw_text="",
        status=(
            OpportunityStatus.archived.value if archived_at else OpportunityStatus.open.value
        ),
        close_date=close_date,
        archived_at=archived_at,
        first_seen_at=NOW - timedelta(days=30),
        last_seen_at=last_seen_at,
        created_at=NOW - timedelta(days=30),
        updated_at=NOW - timedelta(days=30),
    )
    db.add(opp)
    db.flush()
    return opp


def _three_successful_runs(db, source: Source) -> None:
    _run(db, source, finished_at=NOW - timedelta(days=3))
    _run(db, source, finished_at=NOW - timedelta(days=2))
    _run(db, source, finished_at=NOW)


def test_stale_undated_row_is_archived_after_three_misses(tmp_path) -> None:
    create_all()
    db = SessionLocal()
    try:
        org, source = _seed_source(db, "reconcile-a")
        _three_successful_runs(db, source)

        fresh = _opp(db, source, org, title="Fresh", last_seen_at=NOW - timedelta(minutes=2))
        in_window = _opp(
            db, source, org, title="InWindow", last_seen_at=NOW - timedelta(days=2, hours=4)
        )
        stale = _opp(db, source, org, title="Stale", last_seen_at=NOW - timedelta(days=20))
        db.commit()

        archived = archive_unseen_opportunities(db, source, now=NOW)
        db.commit()

        assert archived == 1
        db.refresh(stale)
        db.refresh(fresh)
        db.refresh(in_window)
        assert stale.archived_at is not None
        assert stale.status == OpportunityStatus.archived.value
        assert fresh.archived_at is None
        assert in_window.archived_at is None
    finally:
        db.rollback()
        db.close()


def test_future_close_date_is_never_archived_by_reconciliation() -> None:
    create_all()
    db = SessionLocal()
    try:
        org, source = _seed_source(db, "reconcile-b")
        _three_successful_runs(db, source)
        open_row = _opp(
            db,
            source,
            org,
            title="StillOpen",
            last_seen_at=NOW - timedelta(days=20),
            close_date=NOW + timedelta(days=10),
        )
        db.commit()

        assert archive_unseen_opportunities(db, source, now=NOW) == 0
        db.refresh(open_row)
        assert open_row.archived_at is None
    finally:
        db.rollback()
        db.close()


def test_two_successful_runs_are_not_enough() -> None:
    create_all()
    db = SessionLocal()
    try:
        org, source = _seed_source(db, "reconcile-c")
        _run(db, source, finished_at=NOW - timedelta(days=2))
        _run(db, source, finished_at=NOW)
        _opp(db, source, org, title="Stale", last_seen_at=NOW - timedelta(days=20))
        db.commit()

        assert archive_unseen_opportunities(db, source, now=NOW) == 0
    finally:
        db.rollback()
        db.close()


def test_failed_and_skipped_runs_do_not_count() -> None:
    create_all()
    db = SessionLocal()
    try:
        org, source = _seed_source(db, "reconcile-d")
        _run(db, source, finished_at=NOW - timedelta(days=5))
        _run(db, source, finished_at=NOW - timedelta(days=3))
        _run(db, source, finished_at=NOW, status="failed", found=0)
        _run(db, source, finished_at=NOW, status="skipped", found=0)
        stale = _opp(db, source, org, title="Stale", last_seen_at=NOW - timedelta(days=20))
        db.commit()

        # Only two successes: the failed/skipped ticks must not fill the window.
        assert archive_unseen_opportunities(db, source, now=NOW) == 0
        db.refresh(stale)
        assert stale.archived_at is None
    finally:
        db.rollback()
        db.close()


def test_already_archived_rows_are_left_untouched() -> None:
    create_all()
    db = SessionLocal()
    try:
        org, source = _seed_source(db, "reconcile-e")
        _three_successful_runs(db, source)
        original = NOW - timedelta(days=40)
        row = _opp(
            db,
            source,
            org,
            title="Old",
            last_seen_at=NOW - timedelta(days=60),
            archived_at=original,
        )
        db.commit()

        assert archive_unseen_opportunities(db, source, now=NOW) == 0
        db.refresh(row)
        assert row.archived_at == original
    finally:
        db.rollback()
        db.close()


# ── integration: the runner runs reconciliation only after a successful run ──


import pytest  # noqa: E402


@pytest.mark.asyncio
async def test_runner_reconciles_only_on_success(monkeypatch) -> None:
    import app.scraper.runner as runner
    from app.schemas import OpportunityCreate

    create_all()
    db = SessionLocal()
    try:
        org, source = _seed_source(db, "reconcile-runner")
        db.commit()

        calls: list[str] = []

        async def _fake_scrape(_source, _stats=None):
            return [
                OpportunityCreate(
                    source_id=_source.id,
                    external_id="x1",
                    title="One",
                    entity="Entity",
                    country="Colombia",
                    summary="s",
                    raw_text="r",
                )
            ]

        def _fake_archive(_db, _source, **_kwargs):
            calls.append(_source.key)
            return 0

        monkeypatch.setattr(runner, "_scrape_candidates", _fake_scrape)
        monkeypatch.setattr(runner, "archive_unseen_opportunities", _fake_archive)

        run = await runner.run_source_inline(db, source, org.id)
        assert run.status == "success"
        assert calls == [source.key]

        calls.clear()

        async def _empty_scrape(_source, _stats=None):
            return []

        monkeypatch.setattr(runner, "_scrape_candidates", _empty_scrape)
        run2 = await runner.run_source_inline(db, source, org.id)
        assert run2.status == "degraded"
        assert calls == []
    finally:
        db.rollback()
        db.close()
