"""Automatic recovery of auto-paused sources.

A source is paused automatically after 5 consecutive runs that produced no
usable items (``should_auto_pause``) or after a hard run failure. Two paths can
revive it: the periodic scheduler and ``dispatcher.run_source`` when a request
asks for that source directly. Both must apply the same rule, otherwise the
disable lasts only until the next sweep.

A source that was paused for *zero yield* is empty by nature — its portal
carries no open convocatorias — so reviving it re-runs a scrape that cannot
produce anything and erases the ``consecutive_empty_runs`` evidence that
justified the pause (this is how migration 0023's disables got undone day after
day). Such a source stays paused until a human decides otherwise;
``SCHEDULER_REACTIVATE_ZERO_YIELD=true`` restores the old unconditional
behaviour.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models import Source

# Keep in sync with ``should_auto_pause`` in app/services/scoring.py: a source
# is paused once it reaches this many consecutive empty runs.
ZERO_YIELD_PAUSE_THRESHOLD = 5


def zero_yield_reactivation_allowed() -> bool:
    """Whether the operator opted back into reviving zero-yield sources."""
    return bool(getattr(get_settings(), "scheduler_reactivate_zero_yield", False))


def has_zero_yield_evidence(source: Source) -> bool:
    """True when the source carries the evidence that justified its pause."""
    return int(getattr(source, "consecutive_empty_runs", 0) or 0) >= ZERO_YIELD_PAUSE_THRESHOLD


def is_zero_yield_paused(source: Source) -> bool:
    """True when the source must not be revived automatically."""
    return has_zero_yield_evidence(source) and not zero_yield_reactivation_allowed()


def reactivate_cooled_down_sources(
    db: Session,
    *,
    now: datetime | None = None,
    cutoff_hours: int = 24,
) -> dict[str, int]:
    """Re-enable auto-paused sources that have cooled down.

    A source is reactivated only when it looks like a *recoverable* failure:
    it has been paused for at least ``cutoff_hours`` and it does not carry
    zero-yield evidence. Sources at or above the zero-yield threshold are left
    untouched so the disable decision survives scheduler cycles.
    """
    reference = now or datetime.now(UTC)
    cutoff = reference.replace(tzinfo=None) - timedelta(hours=cutoff_hours)

    paused = list(
        db.scalars(
            select(Source).where(
                Source.auto_paused.is_(True),
                Source.last_run_at.isnot(None),
                Source.last_run_at < cutoff,
            )
        )
    )

    stats: dict[str, int] = {"reactivated": 0, "skipped_zero_yield": 0}
    reactivated: list[Source] = []

    for source in paused:
        if is_zero_yield_paused(source):
            stats["skipped_zero_yield"] += 1
            continue
        source.auto_paused = False
        source.consecutive_empty_runs = 0
        source.selector_failures = 0
        reactivated.append(source)
        stats["reactivated"] += 1

    if reactivated:
        db.flush()

    return stats
