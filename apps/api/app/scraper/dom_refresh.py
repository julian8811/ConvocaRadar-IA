"""Rotating DOM-hash refresh.

``_scrape_candidates`` skips parsing when the listing hash equals
``source.dom_hash``. That is healthy and cheap, but it leaves a source with an
unchanged listing without a parsed tick: the historical auditor can no longer
tell whether the parser still works, and a deployed selector fix stays dormant.

This module clears the fingerprint for a deterministic 1/N slice of the enabled
sources on each nightly sweep. Every source is therefore parsed at least once
per cycle (default 14 days), with the load spread across days instead of a
thundering herd on day one.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime

from sqlalchemy import select

DEFAULT_CYCLE_DAYS = 14


def slice_index(source_id: str | None, cycle_days: int) -> int:
    """Stable bucket 0..cycle_days-1 for a source id."""
    days = max(1, int(cycle_days))
    digest = hashlib.sha256(str(source_id or "").encode("utf-8")).hexdigest()
    return int(digest[:8], 16) % days


def day_index(cycle_days: int, *, today: date | None = None) -> int:
    """Bucket that rotates once per calendar day (UTC)."""
    days = max(1, int(cycle_days))
    current = today or datetime.now(UTC).date()
    return current.toordinal() % days


def refresh_dom_hash_slice(
    db, *, cycle_days: int = DEFAULT_CYCLE_DAYS, today: date | None = None
) -> list[str]:
    """Clear ``dom_hash`` for today's slice of enabled sources.

    Returns the source keys touched. ``cycle_days <= 0`` disables the refresh.
    The caller owns the transaction (a later ``commit`` persists the change).
    """
    if cycle_days <= 0:
        return []
    from app.models import Source

    target = day_index(cycle_days, today=today)
    touched: list[str] = []
    for source in db.scalars(select(Source).where(Source.enabled.is_(True))):
        if source.dom_hash is None:
            continue
        if slice_index(source.id, cycle_days) != target:
            continue
        source.dom_hash = None
        source.selector_failures = 0
        touched.append(source.key)
    if touched:
        db.flush()
    return touched
