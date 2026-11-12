"""Automatic recovery of auto-paused sources.

The scheduler re-tries sources that were paused after a run failure or a run
that produced nothing (``should_auto_pause`` fires at 5 consecutive empty runs).
Without a guard, a source that is empty *by nature* — its feed carries no
open convocatorias — is revived every 24 h and re-scraped forever, and the
reset of ``consecutive_empty_runs`` erases the evidence that justified the
pause in the first place.

This module owns that decision so the scheduler loop stays a thin caller and
the rule is unit-testable: zero-yield evidence keeps a source paused until a
human decides otherwise (``SCHEDULER_REACTIVATE_ZERO_YIELD=true`` restores the
old unconditional behaviour).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models import Source

# Keep in sync with ``should_auto_pause`` in app/services/scoring.py: a source
# is paused once it reaches this many consecutive empty runs.
ZERO_YIELD_PAUSE_THRESHOLD = 5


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
    settings = get_settings()
    reference = now or datetime.now(UTC)
    cutoff = reference.replace(tzinfo=None) - timedelta(hours=cutoff_hours)
    allow_zero_yield = bool(getattr(settings, "scheduler_reactivate_zero_yield", False))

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
        empty_runs = int(source.consecutive_empty_runs or 0)
        if empty_runs >= ZERO_YIELD_PAUSE_THRESHOLD and not allow_zero_yield:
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


def _log_payload(stats: dict[str, int]) -> dict[str, Any]:
    """Structured-log fields for the scheduler, kept small and stable."""
    return {"reactivated": stats["reactivated"], "skipped_zero_yield": stats["skipped_zero_yield"]}
