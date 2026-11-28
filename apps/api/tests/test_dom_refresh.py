"""Rotating DOM-hash refresh: every source gets parsed once per cycle."""

from __future__ import annotations

import os
from collections import Counter
from datetime import date

os.environ.setdefault("DATABASE_URL", "sqlite:///./test_convocaradar.db")

from sqlalchemy import select

from app.db.seed import seed
from app.db.session import SessionLocal
from app.models import Source
from app.scraper.dom_refresh import day_index, refresh_dom_hash_slice, slice_index

CYCLE = 14


def _enabled(db) -> list[Source]:
    return list(db.scalars(select(Source).where(Source.enabled.is_(True))))


def _set_hashes(db, sources: list[Source], value: str = "hash") -> None:
    # Flush only: these tests mutate the shared seeded catalog, so the
    # per-test ``rollback`` must be able to undo it (a commit here leaked
    # dom_hash/selector_failures into every later test in the session).
    for source in sources:
        source.dom_hash = value
        source.selector_failures = 2
    db.flush()


def test_slice_index_is_stable_and_uses_every_bucket() -> None:
    seed()
    db = SessionLocal()
    try:
        buckets = Counter(slice_index(str(s.id), CYCLE) for s in _enabled(db))
    finally:
        db.close()
    assert len(buckets) == CYCLE
    assert min(buckets.values()) > 0


def test_refresh_clears_only_todays_slice() -> None:
    seed()
    db = SessionLocal()
    try:
        enabled = _enabled(db)
        disabled = list(db.scalars(select(Source).where(Source.enabled.is_(False))))
        _set_hashes(db, enabled)
        _set_hashes(db, disabled)
        day = date(2026, 11, 22)

        touched = set(refresh_dom_hash_slice(db, cycle_days=CYCLE, today=day))

        assert touched
        target = day_index(CYCLE, today=day)
        for source in enabled:
            if source.key in touched:
                assert slice_index(str(source.id), CYCLE) == target
                assert source.dom_hash is None
                assert (source.selector_failures or 0) == 0
            else:
                assert source.dom_hash == "hash"
        assert all(source.dom_hash == "hash" for source in disabled)
    finally:
        db.rollback()
        db.close()


def test_a_full_cycle_covers_every_enabled_source_once() -> None:
    seed()
    db = SessionLocal()
    try:
        enabled = _enabled(db)
        expected = {source.key for source in enabled}
        covered: set[str] = set()
        start = date(2026, 1, 1)
        for offset in range(CYCLE):
            _set_hashes(db, enabled)
            day = date.fromordinal(start.toordinal() + offset)
            covered.update(refresh_dom_hash_slice(db, cycle_days=CYCLE, today=day))
        assert covered == expected
    finally:
        db.rollback()
        db.close()


def test_zero_cycle_disables_the_refresh() -> None:
    seed()
    db = SessionLocal()
    try:
        enabled = _enabled(db)
        _set_hashes(db, enabled)
        assert refresh_dom_hash_slice(db, cycle_days=0) == []
        assert all(source.dom_hash == "hash" for source in enabled)
    finally:
        db.rollback()
        db.close()
