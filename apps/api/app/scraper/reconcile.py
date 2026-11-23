"""Row reconciliation: archive the calls a source stopped listing.

A source re-emits its current listing on every run. A row that leaves that
listing without a ``close_date`` used to stay active forever: nothing ever
revisits it, and the expiry sweeper only looks at dated rows. Production
evidence (2026-11-23): 41 SDDE rows stayed active long after their call was
gone from the page.

The rule is deliberately conservative:

* only **successful** runs count toward the window (a ``skipped`` tick with an
  unchanged DOM never parsed the listing; a ``failed`` one never finished it);
* the row must be missing from ``UNSEEN_RUNS_BEFORE_ARCHIVE`` consecutive
  successful runs, measured from the start of the oldest run in that window;
* a row whose own ``close_date`` is still in the future stays open — its data
  says the call is alive;
* archival is reversible: ``archived_at`` + status, never a delete.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import or_, select

from app.models import Opportunity, OpportunityStatus, Source, SourceRun

#: Consecutive successful runs a row may miss before it is archived.
UNSEEN_RUNS_BEFORE_ARCHIVE = 3


def archive_unseen_opportunities(
    db,
    source: Source,
    *,
    keep_runs: int = UNSEEN_RUNS_BEFORE_ARCHIVE,
    now: datetime | None = None,
) -> int:
    """Archive active rows this source has not seen in its last *keep_runs* runs.

    Returns the number of rows archived. Never deletes, never touches a row
    that is still dated in the future, and returns 0 until the source has
    ``keep_runs`` successful runs to compare against.
    """
    if keep_runs < 1:
        return 0

    window = db.scalars(
        select(SourceRun.started_at)
        .where(
            SourceRun.source_id == source.id,
            SourceRun.status == "success",
            SourceRun.started_at.is_not(None),
            SourceRun.finished_at.is_not(None),
        )
        .order_by(SourceRun.finished_at.desc())
        .limit(keep_runs)
    ).all()
    if len(window) < keep_runs:
        return 0

    cutoff = window[-1]
    current = now or datetime.now(UTC).replace(tzinfo=None)
    day_start = current.replace(hour=0, minute=0, second=0, microsecond=0)

    rows = list(
        db.scalars(
            select(Opportunity).where(
                Opportunity.source_id == source.id,
                Opportunity.archived_at.is_(None),
                Opportunity.last_seen_at < cutoff,
                or_(
                    Opportunity.close_date.is_(None),
                    Opportunity.close_date < day_start,
                ),
            )
        )
    )
    if not rows:
        return 0

    archived_at = datetime.now(UTC).replace(tzinfo=None)
    for row in rows:
        row.status = OpportunityStatus.archived.value
        row.archived_at = archived_at
    db.flush()
    return len(rows)
