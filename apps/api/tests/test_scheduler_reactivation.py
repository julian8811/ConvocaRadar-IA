"""Scheduler reactivation of auto-paused sources (T4 ops-prod-hardening).

Production symptom: 58 sources stayed ``auto_paused`` and the scheduler flipped
them back to ``auto_paused = False`` every 24 h while resetting
``consecutive_empty_runs`` to 0. That erased the zero-yield evidence that
paused them in the first place (``should_auto_pause`` fires at 5 consecutive
empty runs) and re-ran a scrape that can only produce nothing — undoing the
zero-yield disable from migration 0023 one day at a time.

Contract: only sources paused for a *recoverable* reason come back
automatically. A source with zero-yield evidence stays paused until a human
acts on it.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.db.session import SessionLocal, create_all
from app.models import Source


@pytest.fixture()
def db():
    create_all()
    session = SessionLocal()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


def _source(db, key: str, **kwargs) -> Source:
    base = {
        "key": key,
        "name": key,
        "base_url": "https://example.com",
        "country": "Colombia",
        "region": "LatAm",
        "source_type": "html",
        "category": ["grants"],
        "enabled": True,
        "auto_paused": True,
        "last_run_at": datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=48),
        "consecutive_empty_runs": 0,
        "selector_failures": 0,
    }
    base.update(kwargs)
    src = Source(**base)
    db.add(src)
    db.flush()
    return src


def test_zero_yield_source_stays_paused(db) -> None:
    from app.scraper.reactivation import reactivate_cooled_down_sources

    src = _source(db, "zero-yield-test", consecutive_empty_runs=5)

    result = reactivate_cooled_down_sources(db)
    db.flush()

    assert src.auto_paused is True
    assert src.consecutive_empty_runs == 5, "yield evidence must not be erased"
    assert result["reactivated"] == 0
    assert result["skipped_zero_yield"] == 1


def test_selector_failure_source_is_reactivated(db) -> None:
    from app.scraper.reactivation import reactivate_cooled_down_sources

    src = _source(db, "selector-fail-test", consecutive_empty_runs=0, selector_failures=3)

    result = reactivate_cooled_down_sources(db)
    db.flush()

    assert src.auto_paused is False
    assert src.selector_failures == 0
    assert result["reactivated"] == 1


def test_recently_paused_source_is_not_touched(db) -> None:
    from app.scraper.reactivation import reactivate_cooled_down_sources

    src = _source(
        db,
        "recent-test",
        last_run_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=2),
    )

    result = reactivate_cooled_down_sources(db)
    db.flush()

    assert src.auto_paused is True
    assert result["reactivated"] == 0
    assert result["skipped_zero_yield"] == 0


def test_zero_yield_reactivation_can_be_enabled_explicitly(db, monkeypatch) -> None:
    """The old behaviour stays reachable through an explicit switch."""
    from app.core.config import get_settings
    from app.scraper.reactivation import reactivate_cooled_down_sources

    monkeypatch.setenv("SCHEDULER_REACTIVATE_ZERO_YIELD", "true")
    get_settings.cache_clear()

    src = _source(db, "zero-yield-optin-test", consecutive_empty_runs=5)

    result = reactivate_cooled_down_sources(db)
    db.flush()

    assert src.auto_paused is False
    assert result["reactivated"] == 1
    assert result["skipped_zero_yield"] == 0


def test_dispatcher_does_not_revive_zero_yield_source(db, monkeypatch) -> None:
    """The dispatch path owns a second auto-recovery branch; it must obey too.

    ``run_source`` used to un-pause any source whose cooldown elapsed and reset
    ``consecutive_empty_runs``, so the scheduler-only guard above was defeated
    on the very next sweep.
    """
    import asyncio

    import app.scraper.dispatcher as dispatcher
    from app.scraper.reactivation import reactivate_cooled_down_sources

    async def stub(_db, _source, organization_id=None):
        return None

    monkeypatch.setattr(dispatcher, "run_source_inline", stub, raising=False)

    src = _source(db, "dispatcher-zero-yield-test", consecutive_empty_runs=5)

    assert reactivate_cooled_down_sources(db)["skipped_zero_yield"] == 1
    db.flush()
    assert src.auto_paused is True and src.consecutive_empty_runs == 5

    asyncio.run(dispatcher.run_source(db, src))
    db.flush()

    assert src.auto_paused is True, "dispatcher.run_source revived a zero-yield source"
    assert src.consecutive_empty_runs == 5, "dispatcher erased the yield evidence"
