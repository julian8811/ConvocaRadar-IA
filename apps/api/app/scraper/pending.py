"""Durable queue for candidates a run could not persist (T5).

Persist caps (``PERSIST_MAX_ITEMS_PER_RUN``) and the timebox exist to protect
sweep latency, but until 2026-11 the overflow was dropped: 10.143 items in 30
days with no way to know whether they were new. The queue keeps them and the
next run of the same source drains them before fetching again, so a persistent
backlog cannot starve.

Idempotency is delegated to ``create_opportunity``: drained rows go through the
same dedup (external_id, then URL, then title), so a queued candidate that the
source re-lists after being persisted simply merges instead of duplicating.

Ordering: FIFO by ``created_at``. Failures retry up to
``PENDING_MAX_ATTEMPTS`` and then park as ``failed`` instead of looping forever.
"""

from __future__ import annotations

import inspect
import time

import structlog
from sqlalchemy import func, select

from app.models import PendingOpportunity, Source
from app.schemas import OpportunityCreate

logger = structlog.get_logger(__name__)

#: Drenaje por corrida. Con ~16 excedentes medios por corrida capada, 50 deja
#: el backlog con crecimiento negativo.
PENDING_DRAIN_BATCH = 50
#: Techo de tiempo del drenaje: deja el resto del presupuesto al scrape nuevo.
PENDING_DRAIN_SECONDS = 60.0
#: Cota dura de la cola por fuente (evita crecimiento sin techo si el parser
#: empieza a producir más de lo que se drena).
PENDING_MAX_DEPTH = 5000
PENDING_MAX_ATTEMPTS = 3


def enqueue_pending(
    db,
    *,
    source_id: str | None,
    organization_id: str | None,
    candidates: list[OpportunityCreate],
    reason: str,
) -> int:
    """Persist overflow candidates into the queue. Returns rows queued."""
    if not candidates or not source_id:
        return 0
    try:
        depth = int(
            db.scalar(
                select(func.count())
                .select_from(PendingOpportunity)
                .where(
                    PendingOpportunity.source_id == source_id,
                    PendingOpportunity.status == "pending",
                )
            )
            or 0
        )
    except Exception:  # pragma: no cover - defensive (mock/session without query)
        depth = 0
    room = max(0, PENDING_MAX_DEPTH - depth)
    batch = candidates[:room]
    for candidate in batch:
        db.add(
            PendingOpportunity(
                source_id=source_id,
                organization_id=organization_id,
                payload=candidate.model_dump(mode="json"),
                reason=reason,
                status="pending",
            )
        )
    if batch:
        db.flush()
    if len(candidates) > len(batch):
        logger.warning(
            "pending_queue_full", source_id=source_id, depth=depth, dropped=len(candidates) - len(batch)
        )
    return len(batch)


async def drain_pending(
    db,
    *,
    source: Source,
    organization_id: str | None = None,
    batch: int = PENDING_DRAIN_BATCH,
    deadline: float | None = None,
) -> tuple[int, int, int]:
    """Persist queued candidates for ``source``. Returns (created, updated, failed)."""
    from app.services.opportunity import create_opportunity

    rows = list(
        db.scalars(
            select(PendingOpportunity)
            .where(
                PendingOpportunity.source_id == source.id,
                PendingOpportunity.status == "pending",
            )
            .order_by(PendingOpportunity.created_at.asc())
            .limit(batch)
        ).all()
    )
    created = updated = failed = 0
    for row in rows:
        if deadline is not None and time.monotonic() >= deadline:
            break
        try:
            data = OpportunityCreate(**row.payload)
            result = create_opportunity(
                db, data, organization_id=row.organization_id or organization_id
            )
            if inspect.isawaitable(result):
                result = await result
            if result.first_seen_at == result.last_seen_at:
                created += 1
            else:
                updated += 1
            row.status = "done"
        except Exception as exc:
            failed += 1
            row.attempts = (row.attempts or 0) + 1
            row.last_error = str(exc)[:500]
            if row.attempts >= PENDING_MAX_ATTEMPTS:
                row.status = "failed"
    if rows:
        db.flush()
    if created or updated or failed:
        logger.info(
            "pending_drained",
            source_key=getattr(source, "key", None),
            created=created,
            updated=updated,
            failed=failed,
        )
    return created, updated, failed
