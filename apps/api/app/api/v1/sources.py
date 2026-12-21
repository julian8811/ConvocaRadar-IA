import concurrent.futures
import math
from datetime import UTC, datetime
import logging
import threading as _base_threading
import time

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query

# Save the real threading.Thread so _background_sweep can restore it
# temporarily when creating a ThreadPoolExecutor (avoids breakage when
# tests monkeypatch threading.Thread).
_original_thread_cls = _base_threading.Thread
from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session, load_only

from app.api.deps import get_current_organization, get_current_user, require_roles
from app.db.seed import seed_default_sources
from app.db.session import get_db, SessionLocal
from app.models import Opportunity, Organization, Source, SourceRun, Task, User
from app.schemas import SourceCreate, SourceHealthRead, SourceRead, SourceRunRead, SourceUpdate
from app.schemas.source import QuarantineRead
from app.services.quarantine import QUARANTINE_REASONS, extract_quarantine_items
from app.scraper.dispatcher import dispatch_block_reason
from app.scraper.dispatcher import run_source as dispatcher_run_source
from app.services import audit, source_due_for_scraping, validate_source_url
from app.services.scoring import (
    calculate_source_health_score,
    health_status_for_score,
)

router = APIRouter()


def _fail_hung_source_runs(db: Session, source_id: str, budget_seconds: float) -> int:
    """Mark orphaned ``running`` rows as failed after a hard-budget timeout.

    Without this, a cancelled run leaves a ``running`` row behind and the
    dispatcher skips the source forever ("duplicate running run").
    """
    now = datetime.now(UTC).replace(tzinfo=None)
    rows = list(
        db.scalars(
            select(SourceRun).where(SourceRun.source_id == source_id, SourceRun.status == "running")
        )
    )
    for run in rows:
        run.status = "failed"
        run.finished_at = run.finished_at or now
        note = "hard budget exceeded (%.0fs)" % budget_seconds
        run.error_message = ((run.error_message or "") + " " + note).strip()[:2000]
    db.commit()
    return len(rows)


def _run_source_via_dispatcher(source_id: str, org_id: str):
    """Sync wrapper — calls dispatcher.run_source via asyncio.run().

    The background sweep runs in a thread (not in the asyncio event loop),
    so we use ``asyncio.run()`` to create a fresh event loop, execute the
    async dispatcher, and close the loop — matching the pattern used by
    the old ``execute_source_run_locally`` wrapper.

    Hard budget: the whole source (fetch + parse + enrich) must finish
    within 2x the per-connector timeout (sdde-bogota ran 370s against a
    180s timeout with no enforcement). ``asyncio.wait_for`` preempts the
    coroutine; orphaned ``running`` rows are failed so the next sweep
    does not skip the source forever.
    """
    import asyncio

    from app.core.config import get_settings
    from app.core.http_client import closing_per_loop_client

    budget_seconds = 2 * get_settings().per_connector_timeout_seconds
    worker_db = SessionLocal()
    try:
        source = worker_db.get(Source, source_id)
        if source is None:
            raise LookupError(f"Source {source_id} no longer exists")

        async def _bounded():
            return await asyncio.wait_for(
                dispatcher_run_source(worker_db, source, org_id),
                timeout=budget_seconds,
            )

        try:
            run = asyncio.run(closing_per_loop_client(_bounded()))
        except asyncio.TimeoutError:
            worker_db.rollback()
            marked = _fail_hung_source_runs(worker_db, source_id, budget_seconds)
            struct_logger.error(
                "run_source.hard_budget_exceeded",
                source_id=source_id,
                budget_seconds=budget_seconds,
                orphaned_runs_marked=marked,
            )
            raise TimeoutError("source hard budget exceeded (%.0fs)" % budget_seconds) from None
        worker_db.commit()
        return run
    except Exception:
        transaction = worker_db.get_transaction()
        if transaction is not None and transaction.is_active:
            worker_db.rollback()
        raise
    finally:
        worker_db.close()


logger = logging.getLogger(__name__)
struct_logger = structlog.get_logger(__name__)


def _load_recent_runs_for_sources(db: Session, sources: list[Source]) -> dict[str, list[SourceRun]]:
    """Batch-load the latest 10 SourceRun per source in a single query.

    Returns ``{source_id: [SourceRun, ...]}`` ordered newest-first per source.

    Only the columns health computation reads are loaded (``load_only``):
    hydrating full rows (``logs``/``progress`` JSON) for thousands of runs
    dominated dashboard cost on production.
    """
    if not sources:
        return {}
    source_ids = [s.id for s in sources]
    all_runs = list(
        db.scalars(
            select(SourceRun)
            .options(
                load_only(
                    SourceRun.id,
                    SourceRun.source_id,
                    SourceRun.status,
                    SourceRun.items_found,
                    SourceRun.items_created,
                    SourceRun.items_updated,
                    SourceRun.started_at,
                    SourceRun.finished_at,
                    SourceRun.created_at,
                )
            )
            .where(SourceRun.source_id.in_(source_ids))
            .order_by(SourceRun.source_id, SourceRun.created_at.desc())
        )
    )
    result: dict[str, list[SourceRun]] = {}
    for run in all_runs:
        bucket = result.get(run.source_id)
        if bucket is None:
            result[run.source_id] = [run]
        elif len(bucket) < 10:
            bucket.append(run)
    return result


def _health_window_days(source: Source) -> int:
    frequency = (source.scraping_frequency or "").lower()
    if frequency in {"hourly", "every_hour"}:
        return 1
    if frequency in {"daily", "every_day"}:
        return 3
    if frequency in {"weekly", "every_week"}:
        return 10
    if frequency in {"monthly", "every_month"}:
        return 40
    return 7


def _days_since_last_success(recent_runs: list[SourceRun], source: Source) -> int | None:
    last_success = next(
        (run for run in recent_runs if run.status in {"success", "skipped"} and run.finished_at),
        None,
    )
    success_at = last_success.finished_at if last_success else source.last_success_at
    if not success_at:
        return None
    return max((datetime.now(UTC).replace(tzinfo=None) - success_at).days, 0)


def _source_coverage_ratios(db: Session, source_id: str) -> tuple[float, float, float]:
    """Compute close_date, amount, and URL coverage ratios for a source.

    Returns ``(close_date_coverage, amount_coverage, url_coverage)`` each
    as a percentage (0.0–100.0). Returns all zeros when the source has no
    opportunities.
    """
    opportunity_scope = Opportunity.source_id == source_id
    total_opps = (
        db.scalar(select(func.count()).select_from(Opportunity).where(opportunity_scope)) or 0
    )
    if total_opps == 0:
        return 0.0, 0.0, 0.0
    with_close_date = (
        db.scalar(
            select(func.count())
            .select_from(Opportunity)
            .where(opportunity_scope, Opportunity.close_date.is_not(None))
        )
        or 0
    )
    with_amount = (
        db.scalar(
            select(func.count())
            .select_from(Opportunity)
            .where(opportunity_scope, Opportunity.funding_amount_value.is_not(None))
        )
        or 0
    )
    with_url = (
        db.scalar(
            select(func.count())
            .select_from(Opportunity)
            .where(opportunity_scope, Opportunity.official_url.is_not(None))
        )
        or 0
    )
    return (
        round((with_close_date / total_opps) * 100, 2),
        round((with_amount / total_opps) * 100, 2),
        round((with_url / total_opps) * 100, 2),
    )


def _source_coverage_ratios_many(
    db: Session, source_ids: list[str]
) -> dict[str, tuple[float, float, float]]:
    """Batch version of :func:`_source_coverage_ratios` (single GROUP BY).

    Perf: the per-source variant costs 4 queries each (~828 for the full
    catalog); this one query feeds dashboards and health lists. Sources
    without opportunities map to all zeros, mirroring the single variant.
    """
    if not source_ids:
        return {}
    rows = db.execute(
        select(
            Opportunity.source_id,
            func.count(),
            func.sum(case((Opportunity.close_date.is_not(None), 1), else_=0)),
            func.sum(case((Opportunity.funding_amount_value.is_not(None), 1), else_=0)),
            func.sum(case((Opportunity.official_url.is_not(None), 1), else_=0)),
        )
        .where(Opportunity.source_id.in_(source_ids))
        .group_by(Opportunity.source_id)
    ).all()
    out: dict[str, tuple[float, float, float]] = {}
    for source_id, total, with_close, with_amount, with_url in rows:
        total = total or 0
        if total == 0:
            out[source_id] = (0.0, 0.0, 0.0)
        else:
            out[source_id] = (
                round(((with_close or 0) / total) * 100, 2),
                round(((with_amount or 0) / total) * 100, 2),
                round(((with_url or 0) / total) * 100, 2),
            )
    for source_id in source_ids:
        out.setdefault(source_id, (0.0, 0.0, 0.0))
    return out


@router.get("/sources", response_model=list[SourceRead])
def list_sources(
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> list[Source]:
    return list(
        db.scalars(
            select(Source).where(
                (Source.organization_id == organization.id) | (Source.organization_id.is_(None))
            )
        )
    )


@router.post("/sources", response_model=SourceRead)
def create_source(
    payload: SourceCreate,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Source:
    source = Source(**payload.model_dump(), organization_id=organization.id)
    try:
        validate_source_url(source)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    db.add(source)
    db.flush()
    audit(db, "create_source", "source", user, source.id)
    db.commit()
    db.refresh(source)
    return source


def _get_source_for_org(db: Session, source_id: str, organization: Organization) -> Source:
    source = db.scalar(
        select(Source).where(
            Source.id == source_id,
            (Source.organization_id == organization.id) | (Source.organization_id.is_(None)),
        )
    )
    if not source:
        raise HTTPException(status_code=404, detail="Source not found")
    return source


def _source_health(
    db: Session,
    source: Source,
    raw_recent_runs: list[SourceRun] | None = None,
    coverage: tuple[float, float, float] | None = None,
) -> SourceHealthRead:
    if raw_recent_runs is None:
        raw_recent_runs = list(
            db.scalars(
                select(SourceRun)
                .where(SourceRun.source_id == source.id)
                .order_by(SourceRun.created_at.desc())
                .limit(10)
            )
        )
    # ``skipped`` (identical DOM) is a healthy tick that measured nothing: it
    # counts as a run and as a success, but stays out of the item averages —
    # otherwise a static catalog drifts to "degraded" with real data behind it.
    recent_runs = [
        run for run in raw_recent_runs if run.status in {"success", "failed", "degraded", "skipped"}
    ]
    measured_runs = [run for run in recent_runs if run.status != "skipped"]
    failures = sum(1 for run in recent_runs if run.status == "failed")
    recent_items_found = sum(run.items_found for run in measured_runs)
    recent_items_created = sum(run.items_created for run in measured_runs)
    recent_items_updated = sum(run.items_updated for run in measured_runs)
    last_run_status = raw_recent_runs[0].status if raw_recent_runs else None
    last_run_duration_seconds = None
    last_completed_run = recent_runs[0] if recent_runs else None
    if last_completed_run and last_completed_run.started_at and last_completed_run.finished_at:
        last_run_duration_seconds = max(
            (last_completed_run.finished_at - last_completed_run.started_at).total_seconds(), 0.0
        )
    successful_runs = sum(1 for run in recent_runs if run.status in {"success", "skipped"})
    run_count = len(recent_runs)
    measured_count = len(measured_runs)
    success_rate = round((successful_runs / run_count) * 100, 2) if run_count else 0.0
    failure_rate = round((failures / run_count) * 100, 2) if run_count else 0.0
    average_items_found = round(recent_items_found / measured_count, 2) if measured_count else 0.0
    days_since_last_success = _days_since_last_success(recent_runs, source)
    stale_days = _health_window_days(source)
    if not raw_recent_runs:
        status = "idle"
    elif not recent_runs:
        status = "idle"
    elif recent_runs[0].status == "failed":
        status = "failing"
    elif recent_runs[0].status == "degraded":
        status = "degraded"
    elif (failure_rate >= 60 and average_items_found <= 1) or (
        days_since_last_success is not None and days_since_last_success >= stale_days * 2
    ):
        status = "failing"
    elif (
        success_rate < 60
        or (average_items_found <= 0 and measured_count >= 2)
        or (days_since_last_success is not None and days_since_last_success >= stale_days)
    ):
        status = "degraded"
    else:
        status = "healthy"

    # Change C: compute coverage percentages from the source's opportunities.
    # A precomputed ``coverage`` tuple avoids the per-source queries when the
    # caller already batched them (dashboards over the full catalog).
    if coverage is None:
        coverage = _source_coverage_ratios(db, source.id)
    close_date_coverage, amount_coverage, url_coverage = coverage

    health_score = calculate_source_health_score(
        success_rate=success_rate,
        avg_items_found=average_items_found,
        close_date_coverage=close_date_coverage,
        amount_coverage=amount_coverage,
        url_coverage=url_coverage,
        freshness_days=days_since_last_success,
        selector_stability=success_rate,  # reuse success_rate as a selector stability proxy
    )
    health_status = health_status_for_score(health_score)

    error_text = (source.last_error or "").lower()
    if not error_text:
        failure_category = None
    elif "403" in error_text or "forbidden" in error_text or "blocked" in error_text:
        failure_category = "blocked_external"
    elif "timeout" in error_text or "timed out" in error_text:
        failure_category = "timeout"
    elif "allowed domains" in error_text or "configuration" in error_text:
        failure_category = "configuration"
    elif "parse" in error_text or "selector" in error_text or "structure" in error_text:
        failure_category = "structure_changed"
    else:
        failure_category = "external_error"

    return SourceHealthRead(
        source_id=source.id,
        key=source.key,
        name=source.name,
        source_type=source.source_type,
        status=status,
        last_run_at=source.last_run_at,
        last_success_at=source.last_success_at,
        last_error=source.last_error,
        recent_runs=len(recent_runs),
        recent_failures=failures,
        recent_items_found=recent_items_found,
        recent_items_created=recent_items_created,
        recent_items_updated=recent_items_updated,
        success_rate=success_rate,
        failure_rate=failure_rate,
        average_items_found=average_items_found,
        last_run_duration_seconds=last_run_duration_seconds,
        days_since_last_success=days_since_last_success,
        last_run_status=last_run_status,
        health_score=health_score,
        health_status=health_status,
        tier=getattr(source, "tier", None),
        auto_paused=getattr(source, "auto_paused", False),
        failure_category=failure_category,
    )


@router.get("/sources/health", response_model=list[SourceHealthRead])
def list_sources_health(
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> list[SourceHealthRead]:
    sources = list(
        db.scalars(
            select(Source).where(
                (Source.organization_id == organization.id) | (Source.organization_id.is_(None))
            )
        )
    )
    runs_by_source = _load_recent_runs_for_sources(db, sources)
    return [_source_health(db, source, runs_by_source.get(source.id, [])) for source in sources]


@router.get("/sources/{source_id}", response_model=SourceRead)
def get_source(
    source_id: str,
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> Source:
    return _get_source_for_org(db, source_id, organization)


@router.patch("/sources/{source_id}", response_model=SourceRead)
def update_source(
    source_id: str,
    payload: SourceUpdate,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Source:
    source = _get_source_for_org(db, source_id, organization)
    if source.organization_id != organization.id:
        raise HTTPException(status_code=403, detail="Shared sources cannot be modified")
    for key, value in payload.model_dump(exclude_unset=True).items():
        setattr(source, key, value)
    try:
        validate_source_url(source)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    audit(db, "update_source", "source", user, source.id)
    db.commit()
    db.refresh(source)
    return source


@router.delete("/sources/{source_id}", status_code=204)
def delete_source(
    source_id: str,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    source = _get_source_for_org(db, source_id, organization)
    if source.organization_id != organization.id:
        raise HTTPException(status_code=403, detail="Shared sources cannot be deleted")
    if source:
        audit(db, "delete_source", "source", user, source.id)
        db.delete(source)
        db.commit()


@router.post("/sources/{source_id}/run", response_model=SourceRunRead)
def run_source(
    source_id: str,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> SourceRun:
    source = _get_source_for_org(db, source_id, organization)
    # Surface dispatcher skip decisions as 409 (not 500/silent re-run):
    # auto-paused inside the 24h cooldown, or a run already in progress.
    # Pause semantics are unchanged — this only reports the decision.
    block = dispatch_block_reason(db, source)
    if block is not None:
        reason = str(block.get("reason"))
        detail: dict[str, object] = {"reason": reason, "source_key": source.key}
        if reason == "paused_cooldown":
            if block.get("retry_after_seconds") is not None:
                detail["retry_after_seconds"] = block["retry_after_seconds"]
            detail["message"] = (
                f"Source '{source.key}' is auto-paused and inside its "
                "24h cooldown. Retry later or unpause it explicitly."
            )
        else:
            if block.get("run_id") is not None:
                detail["run_id"] = block["run_id"]
            detail["message"] = f"Source '{source.key}' already has a run in progress."
        raise HTTPException(status_code=409, detail=detail)
    # Execute directly — Celery worker is not available (Render free tier).
    # schedule_or_execute_source_run with prefer_worker_for_slow=True would
    # try to enqueue, fail, delete, and recreate the SourceRun, which causes
    # a 500 error on slow sources. Execute_locally avoids that entirely.
    from app.services import execute_source_run_locally

    run = execute_source_run_locally(db, source, organization_id=organization.id)
    audit(db, "run_source", "source_run", user, run.id)
    db.commit()
    db.refresh(run)
    return run


@router.post("/sources/run-all", response_model=dict, status_code=202)
def run_all_sources(
    force: bool = Query(default=False, description="Bypass the scheduling-frequency check"),
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(require_roles("admin", "manager")),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    """Start a background sweep of all enabled sources.

    Responds ``202 started`` immediately after creating the minimal Task
    row: the catalog load, the per-source due/skip evaluation, and the
    sweep itself run in a daemon thread. Use GET /api/v1/tasks/{task_id}
    (or /sources/health) to monitor progress.

    When ``force=true``, all enabled sources are processed regardless of
    their ``scraping_frequency`` or ``last_run_at``.

    PR4-2: structured log lines are emitted at every decision point so
    the run-all empty-return bug can be diagnosed from the log output:
    - ``run_all.sources_loaded`` — how many sources were loaded
    - ``run_all.skip`` — per-source skip reason (frequency, last_run_at, elapsed)
    - ``run_all.completed`` — final processed/skipped counts

    T2: these decision logs are emitted from the background thread (not
    synchronously) so the HTTP response is never held behind a slow
    catalog or a cold database.
    """
    import threading

    org_id = organization.id

    # T2 (runall-abort): create only the minimal Task row synchronously so
    # the endpoint can answer 202 immediately. Everything heavy — catalog
    # load, due/skip evaluation, sweep execution — runs in _background_sweep.
    # Audit semantics, org/enabled filters, and the force flag are unchanged.
    sweep_task = Task(
        organization_id=org_id,
        task_type="source_sweep",
        provider="local",
        status="queued",
        payload={"force": force},
        result={"completed": 0, "processed": 0, "failed": 0, "total": 0},
    )
    db.add(sweep_task)
    db.flush()
    sweep_task_id = sweep_task.id

    def _background_sweep() -> None:
        from app.core.config import get_settings

        settings = get_settings()
        processed = 0
        failed = 0
        total_due = 0
        due_source_items: list[dict[str, str]] = []

        def _update_sweep_task(
            *, status: str, processed: int, failed: int, finished: bool = False
        ) -> None:
            progress_db = SessionLocal()
            try:
                task = progress_db.get(Task, sweep_task_id)
                if task is None:
                    return
                task.status = status
                task.started_at = task.started_at or datetime.now(UTC).replace(tzinfo=None)
                task.result = {
                    "completed": processed + failed,
                    "processed": processed,
                    "failed": failed,
                    "total": total_due,
                }
                if finished:
                    task.finished_at = datetime.now(UTC).replace(tzinfo=None)
                progress_db.commit()
            except Exception as exc:
                # Progress writes are observability-only: they must never be
                # able to kill the sweep (e.g. sqlite "database is locked").
                struct_logger.warning(
                    "run_all.progress_update_failed",
                    error_type=type(exc).__name__,
                    error_message=str(exc)[:500],
                )
            finally:
                progress_db.close()

        def _record_sweep_scope(*, total: int, due: int, skipped: int) -> None:
            """Persist the catalog counts on the Task payload (observability-only)."""
            scope_db = SessionLocal()
            try:
                task = scope_db.get(Task, sweep_task_id)
                if task is None:
                    return
                task.payload = {
                    "total_sources": total,
                    "sources_due": due,
                    "sources_skipped": skipped,
                    "force": force,
                }
                task.result = {
                    "completed": 0,
                    "processed": 0,
                    "failed": 0,
                    "total": due,
                }
                scope_db.commit()
            except Exception as exc:
                struct_logger.warning(
                    "run_all.progress_update_failed",
                    error_type=type(exc).__name__,
                    error_message=str(exc)[:500],
                )
            finally:
                scope_db.close()

        try:
            # T2: the catalog load + due/skip evaluation live here, inside
            # the background thread on a worker-owned session — never on
            # the request transaction.
            worker_db = SessionLocal()
            try:
                sources = list(
                    worker_db.scalars(
                        select(Source).where(
                            Source.enabled.is_(True),
                            (Source.organization_id == org_id) | (Source.organization_id.is_(None)),
                        )
                    )
                )
                struct_logger.info(
                    "run_all.sources_loaded",
                    sources_loaded=len(sources),
                    force=force,
                    org_id=org_id,
                )
                now = datetime.now(UTC).replace(tzinfo=None)
                due_sources: list[Source] = []
                for source in sources:
                    if force or source_due_for_scraping(source, now=now):
                        struct_logger.info(
                            "run_all.process",
                            source_id=str(source.id),
                            source_key=source.key,
                            reason="forced" if force else "due",
                            frequency=(source.scraping_frequency or "daily").lower(),
                        )
                        due_sources.append(source)
                    else:
                        frequency = (source.scraping_frequency or "daily").lower()
                        last_run = source.last_run_at
                        elapsed_seconds = (now - last_run).total_seconds() if last_run else None
                        struct_logger.info(
                            "run_all.skip",
                            source_id=str(source.id),
                            source_key=source.key,
                            reason="not_due",
                            frequency=frequency,
                            last_run_at=last_run.isoformat() if last_run else None,
                            elapsed_seconds=elapsed_seconds,
                        )
                struct_logger.info(
                    "run_all.decision_summary",
                    sources_due=len(due_sources),
                    sources_skipped=len(sources) - len(due_sources),
                    total=len(sources),
                )

                # Materialize primitive values before the worker session
                # closes: ORM instances cannot safely leave their session.
                due_source_items = [
                    {"id": str(source.id), "key": source.key} for source in due_sources
                ]
                total_due = len(due_source_items)
                scope_total = len(sources)
                scope_skipped = len(sources) - len(due_sources)
            finally:
                worker_db.close()
            _record_sweep_scope(total=scope_total, due=total_due, skipped=scope_skipped)
            _update_sweep_task(status="running", processed=0, failed=0)
            saved_thread = _base_threading.Thread
            _base_threading.Thread = _original_thread_cls
            if settings.database_url.startswith("sqlite"):
                max_workers = 1
            else:
                max_workers = (
                    min(
                        len(due_source_items),
                        max(1, settings.scraping_max_concurrency),
                    )
                    if due_source_items
                    else 1
                )
            # The previous fixed global timeout (2x one connector timeout)
            # could abort a full catalog even while its connectors were
            # completing normally. Scale the sweep window to the number of
            # worker batches so every enabled source gets its turn.
            sweep_timeout = settings.per_connector_timeout_seconds * max(
                1, math.ceil(len(due_source_items) / max_workers)
            ) + min(30.0, max(1.0, settings.per_connector_timeout_seconds * 0.25))
            pool = concurrent.futures.ThreadPoolExecutor(max_workers=max_workers)
            try:
                futs = {}
                for source_info in due_source_items:
                    fut = pool.submit(_run_source_via_dispatcher, source_info["id"], org_id)
                    futs[fut] = source_info
                _base_threading.Thread = saved_thread
                pending = set(futs)
                deadline = time.monotonic() + sweep_timeout
                while pending:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    completed, pending = concurrent.futures.wait(
                        pending,
                        timeout=remaining,
                        return_when=concurrent.futures.FIRST_COMPLETED,
                    )
                    if not completed:
                        break
                    for fut in completed:
                        source_info = futs[fut]
                        try:
                            fut.result()
                            processed += 1
                        except Exception as exc:
                            failed += 1
                            struct_logger.error(
                                "run_all.source_failed",
                                source_id=source_info["id"],
                                source_key=source_info["key"],
                                error_type=type(exc).__name__,
                                error_message=str(exc)[:500],
                            )
                        _update_sweep_task(status="running", processed=processed, failed=failed)
                for fut in pending:
                    source_info = futs[fut]
                    fut.cancel()
                    failed += 1
                    struct_logger.error(
                        "run_all.source_timeout",
                        source_id=source_info["id"],
                        source_key=source_info["key"],
                        timeout_seconds=settings.per_connector_timeout_seconds,
                    )
                    _update_sweep_task(status="running", processed=processed, failed=failed)
            finally:
                _base_threading.Thread = saved_thread
                # A connector may block in third-party code that cannot be
                # cancelled by Python. Do not let one such thread prevent the
                # sweep task (or the API process) from completing.
                pool.shutdown(wait=False, cancel_futures=True)
            final_status = (
                "success" if failed == 0 else ("failed" if processed == 0 else "degraded")
            )
            _update_sweep_task(
                status=final_status, processed=processed, failed=failed, finished=True
            )
            struct_logger.info(
                "run_all.completed",
                processed=processed,
                failed=failed,
                total=total_due,
            )
        except Exception as exc:
            remaining = max(total_due - processed, failed)
            _update_sweep_task(
                status="failed", processed=processed, failed=remaining, finished=True
            )
            struct_logger.exception("run_all.sweep_failed", error_message=str(exc)[:500])

    audit(db, "run_source_sweep_dispatched", "source_sweep", user, None)
    db.commit()
    threading.Thread(target=_background_sweep, daemon=True).start()
    # T2: counts are unknown until the background thread loads the catalog —
    # the client follows progress via task_id.
    return {
        "status": "started",
        "task_id": sweep_task_id,
        "sources": 0,
        "sources_due": 0,
        "sources_skipped": 0,
    }


@router.get("/sources/{source_id}/runs", response_model=list[SourceRunRead])
def list_runs(
    source_id: str,
    limit: int = Query(default=50, description="Max runs to return"),
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> list[SourceRun]:
    _get_source_for_org(db, source_id, organization)
    return list(
        db.scalars(
            select(SourceRun)
            .where(SourceRun.source_id == source_id)
            .order_by(SourceRun.created_at.desc())
            .limit(limit)
        )
    )


@router.get("/source-runs/{run_id}", response_model=SourceRunRead)
def get_run(
    run_id: str,
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> SourceRun:
    run = db.scalar(
        select(SourceRun)
        .join(Source, Source.id == SourceRun.source_id)
        .where(
            SourceRun.id == run_id,
            (Source.organization_id == organization.id) | (Source.organization_id.is_(None)),
        )
    )
    if not run:
        raise HTTPException(status_code=404, detail="Source run not found")
    return run


@router.get("/sources/{source_id}/health", response_model=SourceHealthRead)
def get_source_health(
    source_id: str,
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> SourceHealthRead:
    source = _get_source_for_org(db, source_id, organization)
    return _source_health(db, source)


@router.get("/sources/{source_id}/quarantine", response_model=QuarantineRead)
def get_source_quarantine(
    source_id: str,
    reason: str | None = Query(
        default=None,
        description=f"Filter by discard reason: {', '.join(QUARANTINE_REASONS)}",
    ),
    limit_runs: int = Query(default=10, ge=1, le=50, description="Recent runs to scan"),
    limit_items: int = Query(default=100, ge=1, le=500, description="Max items to return"),
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> QuarantineRead:
    """List candidates this source discarded, with reasons (T4 fortalecer-201).

    Discards (noise, duplicates, dead URLs, validation rejects) are stored
    as ``{"level": "quarantine"}`` entries in the existing ``SourceRun.logs``
    JSON column — no new tables. Runs are scanned newest-first; ``total``
    counts all matches while ``items`` is capped at ``limit_items``.
    """
    source = _get_source_for_org(db, source_id, organization)
    if reason is not None and reason not in QUARANTINE_REASONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown reason '{reason}'. Valid: {', '.join(QUARANTINE_REASONS)}",
        )
    runs = list(
        db.scalars(
            select(SourceRun)
            .where(SourceRun.source_id == source.id)
            .order_by(SourceRun.created_at.desc())
            .limit(limit_runs)
        )
    )
    total, items = extract_quarantine_items(runs, reason=reason, limit=limit_items)
    return QuarantineRead(source_id=source.id, total=total, items=items)  # type: ignore[arg-type]


@router.post("/sources/claim-defaults")
def claim_default_sources(
    force: bool = False,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, int]:
    """Claim or reseed the default source catalog for the calling org.

    Any non-admin user can call this when their org has no sources.
    With ``force=true``, even sources owned by another org are reassigned.
    """
    before_total = (
        db.scalar(
            select(func.count())
            .select_from(Source)
            .where(or_(Source.organization_id == organization.id, Source.organization_id.is_(None)))
        )
        or 0
    )
    stats = seed_default_sources(db, organization, force=force)
    after_total = (
        db.scalar(
            select(func.count())
            .select_from(Source)
            .where(or_(Source.organization_id == organization.id, Source.organization_id.is_(None)))
        )
        or 0
    )
    db.commit()
    audit(db, "claim_default_sources", "source", user, organization.id)
    return {**stats, "force": force, "before_total": before_total, "after_total": after_total}


@router.post("/sources/{source_id}/diagnose-selectors")
async def diagnose_selectors_endpoint(
    source_id: str,
    payload: dict | None = None,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Pillar 5: inspect live HTML DOM with selectolax and rank candidate CSS selectors."""
    from app.schemas import SelectorDiagnosticRead, SelectorDiagnosticRequest
    from app.services.selector_diagnostics import diagnose_source_selectors

    source = _get_source_for_org(db, source_id, organization)
    req = SelectorDiagnosticRequest(**(payload or {}))

    if req.apply and user.role not in {"admin", "manager"}:
        raise HTTPException(
            status_code=403,
            detail="Only admins or managers can persist diagnosed selectors",
        )

    try:
        report = await diagnose_source_selectors(source, url=req.url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    if req.apply and report["candidates"]:
        best_selector = report["candidates"][0]["selector"]
        cfg = dict(source.connector_config or {})
        selectors = dict(cfg.get("selectors") or {})
        selectors["item"] = best_selector
        cfg["selectors"] = selectors
        source.connector_config = cfg
        report["current_selectors"] = selectors
        report["applied"] = True
        audit(db, "apply_source_selectors", "source", user, source.id)
        db.commit()

    return SelectorDiagnosticRead(**report)
