import asyncio
import logging
import time
from collections import defaultdict, deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, cast

import httpx
import pydantic
import structlog
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from app.api.v1.router import api_router
from app.connectors.health_check import check_playwright_binary, check_pypdf_import
from app.core.config import check_production_sqlite, get_settings
from app.core.http_client import close_async_client, close_sync_client, http_client
from app.core.logging import configure_logging
from app.db.bootstrap import ensure_bootstrap_data

configure_logging()
settings = get_settings()

# Warn if someone deploys with the SQLite default in production
check_production_sqlite()
logger = logging.getLogger(__name__)
struct_logger = structlog.get_logger(__name__)

if settings.sentry_dsn:
    try:
        import sentry_sdk
        from sentry_sdk.integrations.fastapi import FastApiIntegration

        # PII off by default — ConvocaRadar is a B2B tool for funding teams;
        # we do not want tokens, emails, or opportunity text flowing into Sentry.
        # Set SENTRY_SEND_DEFAULT_PII=true in env to opt in if needed.
        send_pii = bool(getattr(settings, "sentry_send_default_pii", False))
        sentry_sdk.init(
            dsn=settings.sentry_dsn,
            integrations=[FastApiIntegration()],
            traces_sample_rate=0.1,
            send_default_pii=send_pii,
        )
    except ImportError:
        logger.warning("Sentry DSN configured but sentry-sdk is not installed")


async def _run_periodic_source_sweep(interval_seconds: int | None = None) -> None:
    """Every ``interval_seconds`` (default 30 min), trigger a sweep of all
    enabled sources. Redis is not reachable on the free tier, so we use
    an asyncio loop instead of the Celery beat schedule. The sweep runs
    inline (same process) using the existing ``execute_source_run_locally``
    codepath. Failures for individual sources are logged and skipped; a
    single bad source does not kill the sweep.

    As a side-effect, every ``WEEKLY_DIGEST_SECONDS`` (default 7 days) we
    also send the weekly digest for every org that has at least one
    organization. The digest is best-effort: a hard SMTP failure logs a
    warning and the loop keeps running.
    """
    from datetime import UTC, datetime, timedelta

    scheduler_settings = get_settings()
    interval_seconds = interval_seconds or scheduler_settings.scheduler_interval_seconds
    weekly_digest_seconds = scheduler_settings.weekly_digest_interval_seconds
    last_digest_at: datetime | None = None
    last_nightly_date = None
    last_expiry_date = None

    await asyncio.sleep(scheduler_settings.scheduler_initial_delay_seconds)
    while True:
        try:
            from sqlalchemy import select

            from app.db.session import SessionLocal
            from app.models import Organization, Source
            from app.scraper.dispatcher import run_source
            from app.services import (
                send_weekly_digest,
                source_due_for_scraping,
            )

            db = SessionLocal()
            try:
                # Recover stale runs before starting new sweeps
                from app.scraper.recovery import mark_stale_runs_failed as _recover

                _recovered = _recover(db)
                if _recovered:
                    struct_logger.info("stale_runs_recovered", count=_recovered)
                orgs = db.scalars(select(Organization)).all()
                if orgs:
                    # Send pending alerts (uses Resend when configured)
                    from app.api.v1.alerts import send_pending_alerts

                    try:
                        send_pending_alerts(db)
                        db.flush()
                    except Exception as exc:
                        struct_logger.warning("send_pending_alerts_failed", error=str(exc))

                    # Reactivate auto-paused sources that have cooled down.
                    # Zero-yield sources stay paused (see app/scraper/reactivation.py):
                    # reviving them only burns a scrape and erases the evidence.
                    from app.scraper.reactivation import reactivate_cooled_down_sources

                    try:
                        _reactivation = reactivate_cooled_down_sources(db)
                        if _reactivation["reactivated"] or _reactivation["skipped_zero_yield"]:
                            struct_logger.info(
                                "scheduler_reactivation",
                                reactivated=_reactivation["reactivated"],
                                skipped_zero_yield=_reactivation["skipped_zero_yield"],
                            )
                    except Exception as exc:  # noqa: BLE001 - scheduler must not die
                        struct_logger.warning("scheduler_reactivation_failed", error=str(exc))

                    # Batch score unscored opportunities for each org
                    from app.models import Opportunity, OpportunityScore, OrganizationProfile
                    from app.services.scoring import calculate_score

                    for org in orgs:
                        try:
                            profile = db.scalar(
                                select(OrganizationProfile).where(
                                    OrganizationProfile.organization_id == org.id
                                )
                            )
                            if not profile:
                                continue
                            scored_ids = db.scalars(
                                select(OpportunityScore.opportunity_id).where(
                                    OpportunityScore.organization_id == org.id
                                )
                            ).all()
                            unscored = list(
                                db.scalars(
                                    select(Opportunity)
                                    .where(
                                        Opportunity.organization_id == org.id,
                                        ~Opportunity.id.in_(scored_ids),
                                    )
                                    .limit(100)
                                )
                            )
                            if unscored:
                                for opp in unscored:
                                    try:
                                        calculate_score(db, opp, profile)
                                    except Exception:
                                        continue
                                db.flush()
                                struct_logger.info(
                                    "batch_scoring_complete",
                                    org_id=org.id,
                                    scored=len(unscored),
                                )
                        except Exception as exc:
                            struct_logger.warning(
                                "batch_scoring_failed", org_id=org.id, error=str(exc)
                            )

                    sources = list(db.scalars(select(Source).where(Source.enabled.is_(True))))
                    total = len(sources)
                    # Corrida nocturna (odd/tasks/corrida-nocturna-1am.md): en el
                    # primer tick >= nightly_sweep_hour (COT) fuerza TODAS las
                    # habilitadas una vez por día. Solo corre donde vive el
                    # scheduler (worker); api lo tiene deshabilitado.
                    from app.services.connectors import COT as _COT
                    from app.services.connectors import _nightly_force_due

                    _cot_now = datetime.now(_COT)
                    if _nightly_force_due(
                        _cot_now,
                        hour=scheduler_settings.nightly_sweep_hour,
                        enabled=scheduler_settings.nightly_sweep_enabled,
                        last_forced_date=last_nightly_date,
                    ):
                        # Rotating parse refresh: clear today's 1/N slice of
                        # dom_hash before forcing the sweep, so every source is
                        # parsed at least once per cycle (auditor evidence + a
                        # deployed selector fix cannot stay dormant).
                        from app.scraper.dom_refresh import refresh_dom_hash_slice

                        try:
                            _refreshed = refresh_dom_hash_slice(
                                db, cycle_days=scheduler_settings.parse_refresh_days
                            )
                            if _refreshed:
                                struct_logger.info(
                                    "dom_hash_refresh_slice",
                                    count=len(_refreshed),
                                    cycle_days=scheduler_settings.parse_refresh_days,
                                )
                        except Exception as exc:  # noqa: BLE001 - never kill the sweep
                            struct_logger.warning(
                                "dom_hash_refresh_failed", error=str(exc)
                            )
                        raw_due = list(sources)
                        last_nightly_date = _cot_now.date()
                        struct_logger.info(
                            "nightly_sweep_start",
                            sources_forced=len(raw_due),
                            cot_hour=_cot_now.hour,
                        )
                    else:
                        raw_due = [s for s in sources if source_due_for_scraping(s)]
                    # Sweeper diario de vencidas (vigencia S4): purga
                    # close_date pasada con backup rotativo (S3/Minio).
                    # Best-effort: el backup fallido aborta dentro de la
                    # función; aquí solo se loguea y el sweep sigue.
                    if _nightly_force_due(
                        _cot_now,
                        hour=scheduler_settings.expiry_sweep_hour,
                        enabled=scheduler_settings.expiry_sweep_enabled,
                        last_forced_date=last_expiry_date,
                    ):
                        last_expiry_date = _cot_now.date()
                        try:
                            from app.services.expiry import (
                                purge_expired_opportunities as _purge_expired,
                            )

                            _exp_result = _purge_expired(
                                db,
                                backup_retain=scheduler_settings.expiry_backup_retain_days,
                            )
                            struct_logger.info("expiry_sweep_complete", **_exp_result)
                        except Exception as exc:
                            struct_logger.warning("expiry_sweep_failed", error=str(exc))
                    # T5b: drenar backlog de fuentes que el scheduler no va a
                    # correr (auto_paused). Independiente del pause y acotado:
                    # hasta 5 fuentes por ciclo. No gasta scrape ni reactiva.
                    try:
                        from app.scraper.pending import (
                            drain_backlog_sources as _drain_backlog,
                        )

                        _backlog = await _drain_backlog(db)
                        if _backlog.get("sources"):
                            struct_logger.info("pending_backlog_drained", **_backlog)
                    except Exception as exc:
                        struct_logger.warning("pending_backlog_drain_failed", error=str(exc))
                    # Priority-sorted queue: strategic first, then complementary/experimental
                    try:
                        from app.scraper.priority_queue import (
                            build_priority_queue,
                            partition_by_tier,
                        )

                        _pq = build_priority_queue(raw_due)
                        due_sources = _pq.drain_ordered()
                        _tier_buckets = partition_by_tier(due_sources)
                    except Exception:
                        due_sources = raw_due
                        _tier_buckets = None
                    # T3: per-tier concurrency + global cap. Bounded total:
                    # min(6, SCRAPING_MAX_CONCURRENCY), at least 1 — same as
                    # before; tiers only subdivide it (3/2/1 defaults).
                    from app.scraper.metrics import record_sweep_end, record_sweep_start

                    max_conc = scheduler_settings.global_concurrency_cap()
                    global_sem = asyncio.Semaphore(max_conc)
                    tier_sems = {
                        tier: asyncio.Semaphore(scheduler_settings.tier_concurrency(tier))
                        for tier in ("strategic", "complementary", "experimental")
                    }
                    if _tier_buckets is None:
                        from app.scraper.priority_queue import tier_bucket

                        _tier_buckets = {"strategic": [], "complementary": [], "experimental": []}
                        for _s in due_sources:
                            _tier_buckets[tier_bucket(getattr(_s, "tier", None))].append(_s)

                    # The per-source sessions below update the same ``sources``
                    # rows this session just locked (recovery, alert sending,
                    # auto-reactivation). Holding this transaction open across
                    # the gather deadlocks the sweep forever, so release it first.
                    sweep_org_id = orgs[0].id
                    tier_jobs = [
                        (src.id, src.key or src.id, tier)
                        for tier in ("strategic", "complementary", "experimental")
                        for src in _tier_buckets.get(tier, [])
                    ]
                    db.commit()

                    async def _run_one(src_id, src_key, tier_sem) -> int:
                        async with global_sem, tier_sem:
                            # Use a dedicated session per source to avoid
                            # concurrent use of the shared Session and to
                            # keep advisory locks isolated per transaction.
                            from app.db.session import SessionLocal as _SessionLocal

                            _db = _SessionLocal()
                            try:
                                _fresh = _db.get(Source, src_id)
                                if _fresh is None:
                                    return 0
                                result = await run_source(_db, _fresh, organization_id=sweep_org_id)
                                if result is not None:
                                    _db.commit()
                                    return 1
                                _db.rollback()
                                return 0
                            except Exception as exc:
                                _db.rollback()
                                struct_logger.warning(
                                    "sweep_source_failed",
                                    source=src_key,
                                    error=str(exc),
                                )
                                return 0
                            finally:
                                _db.close()

                    sweep_start = record_sweep_start()
                    try:
                        if due_sources:
                            # Strategic buckets first (priority order preserved).
                            coros = [
                                _run_one(src_id, src_key, tier_sems[tier])
                                for src_id, src_key, tier in tier_jobs
                            ]
                            results = await asyncio.gather(*coros, return_exceptions=False)
                            run_count = sum(results)
                        else:
                            run_count = 0
                        try:
                            db.commit()
                        except Exception:
                            db.rollback()
                    finally:
                        sweep_duration_s = record_sweep_end(sweep_start)
                    struct_logger.info(
                        "periodic_sweep_complete",
                        total=total,
                        due=run_count,
                        concurrency=max_conc,
                        tier_concurrency={
                            t: scheduler_settings.tier_concurrency(t) for t in tier_sems
                        },
                        sweep_duration_s=sweep_duration_s,
                    )

                    # Post-sweep automated matching, deadline alerts, saved searches & auto-dispatch
                    try:
                        from app.models import Opportunity as _Opp, OpportunityAxisMatch as _OAM, OpportunityStatus as _OS
                        from app.services.alerts import (
                            dispatch_pending_alerts as _dispatch_pending,
                            generate_deadline_alerts as _gen_deadlines,
                            run_saved_searches as _run_saved,
                        )
                        from app.worker import faculty_match_task as _match_task

                        matched_subq = select(_OAM.opportunity_id)
                        unmatched_ids = list(
                            db.scalars(
                                select(_Opp.id)
                                .where(
                                    _Opp.status != _OS.archived.value,
                                    _Opp.status != _OS.closed.value,
                                    ~_Opp.id.in_(matched_subq),
                                )
                                .order_by(_Opp.created_at.desc())
                                .limit(50)
                            )
                        )
                        if unmatched_ids:
                            await _match_task(db, unmatched_ids)
                        for _org in orgs:
                            _gen_deadlines(db, _org.id)
                            _run_saved(db, _org.id)
                            _dispatch_pending(db, _org.id, limit=25)
                        db.commit()
                    except Exception as exc:  # noqa: BLE001 - best-effort post-sweep
                        db.rollback()
                        struct_logger.warning("post_sweep_automation_failed", error=str(exc))

                    # Weekly digest. Fires at most once per process lifetime
                    # interval, so a long-running API instance stays under
                    # quota. Restarting the API restarts the timer — that's
                    # fine for a v1 cron substitute on Render's free tier.
                    now = datetime.now(UTC).replace(tzinfo=None)
                    if (
                        last_digest_at is None
                        or (now - last_digest_at).total_seconds() >= weekly_digest_seconds
                    ):
                        delivered_count = 0
                        for org in orgs:
                            try:
                                from app.services.alerts import run_weekly_faculty_bulletins

                                run_weekly_faculty_bulletins(db, org.id)
                                if send_weekly_digest(db, org.id):
                                    delivered_count += 1
                            except Exception as exc:
                                struct_logger.warning(
                                    "weekly_digest_failed",
                                    organization_id=org.id,
                                    error=str(exc),
                                )
                        last_digest_at = now
                        struct_logger.info(
                            "weekly_digest_complete",
                            orgs=len(orgs),
                            delivered=delivered_count,
                        )
                else:
                    struct_logger.info("sweep_no_orgs")
            finally:
                db.close()
        except Exception as exc:
            struct_logger.warning("periodic_sweep_failed", error=str(exc))
        await asyncio.sleep(interval_seconds)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    ensure_bootstrap_data()

    # Reconcile interrupted source runs/tasks immediately on boot. Waiting
    # for the scheduler's initial delay left stale UI entries visible after
    # a container restart.
    from app.db.session import SessionLocal
    from app.scraper.recovery import mark_stale_runs_failed

    recovery_db = SessionLocal()
    try:
        recovered = mark_stale_runs_failed(recovery_db)
        recovery_db.commit()
        if recovered:
            struct_logger.info("startup_stale_runs_recovered", count=recovered)
    finally:
        recovery_db.close()

    # Run scraper infrastructure health checks (non-blocking, warnings only).
    # Both functions handle their own errors internally and return bool.
    check_playwright_binary()
    check_pypdf_import()

    # Pre-warm the shared HTTPX client singletons for connection pooling.
    # The call is lazy — it creates the client if not yet initialized.
    await http_client()

    # Background scheduler: every 30 minutes, run all enabled sources
    # via an asyncio loop instead of a Celery beat schedule.
    import asyncio

    scheduler_task = (
        asyncio.create_task(_run_periodic_source_sweep()) if settings.scheduler_enabled else None
    )
    try:
        yield
    finally:
        if scheduler_task is not None:
            scheduler_task.cancel()
        # Gracefully release pooled connections on shutdown.
        # close_sync_client is sync + blocking (TCP teardown); offload to
        # a thread so it doesn't block the async lifespan handler.
        import asyncio

        await close_async_client()
        await asyncio.to_thread(close_sync_client)


# Docs gating: Swagger UI, ReDoc and the OpenAPI schema expose endpoint
# structure to anyone who can reach them, so they are only served in
# development. Outside development every docs URL is None (FastAPI then
# answers 404), and the rate-limit bypass set below intentionally does
# NOT include these paths — wherever they are served they count toward
# the caller's bucket like any other endpoint.
_docs_enabled = settings.app_env.strip().lower() == "development"
app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    lifespan=lifespan,
    docs_url="/docs" if _docs_enabled else None,
    redoc_url="/redoc" if _docs_enabled else None,
    openapi_url="/openapi.json" if _docs_enabled else None,
)
app.state.rate_limits = defaultdict(deque)


@app.middleware("http")
async def request_context_middleware(request: Request, call_next):
    request_id = request.headers.get("X-Request-ID") or f"req-{int(time.time() * 1000)}"
    # Stash on request.state so exception handlers can read it even when the
    # structlog contextvars are cleared by the time they run.
    request.state.request_id = request_id
    # Bind the request_id into structlog contextvars so every log line emitted
    # while handling this request carries the correlation id without having to
    # pass it around manually.
    structlog.contextvars.bind_contextvars(
        request_id=request_id,
        method=request.method,
        path=request.url.path,
    )
    try:
        response = await call_next(request)
    finally:
        structlog.contextvars.clear_contextvars()
    response.headers["X-Request-ID"] = request_id
    return response


# ---------------------------------------------------------------------------
# Global exception handlers
#
# Order matters: FastAPI matches handlers by MRO, so the more specific ones
# (SQLAlchemyError, httpx.HTTPError, pydantic.ValidationError) are registered
# AFTER the catch-all Exception handler would catch them. The
# @app.exception_handler decorator registers in reverse, so we register the
# specific handlers FIRST and the generic one last to keep specificity ordering
# correct.
# ---------------------------------------------------------------------------


async def sqlalchemy_exception_handler(request: Request, exc: SQLAlchemyError) -> JSONResponse:
    struct_logger.exception(
        "sqlalchemy_error",
        error_type=type(exc).__name__,
    )
    return _error_response(
        request=request,
        status_code=500,
        detail="Internal server error",
    )


async def httpx_exception_handler(request: Request, exc: httpx.HTTPError) -> JSONResponse:
    struct_logger.warning(
        "upstream_http_error",
        error_type=type(exc).__name__,
        error_message=str(exc),
    )
    return _error_response(
        request=request,
        status_code=502,
        detail="Upstream service unavailable",
    )


async def validation_exception_handler(
    request: Request, exc: pydantic.ValidationError
) -> JSONResponse:
    # Mirror FastAPI's default shape so existing clients keep working.
    return _error_response(
        request=request,
        status_code=422,
        detail=exc.errors(),
    )


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    struct_logger.exception(
        "unhandled_exception",
        error_type=type(exc).__name__,
    )
    return _error_response(
        request=request,
        status_code=500,
        detail="Internal server error",
    )


def _error_response(*, request: Request, status_code: int, detail) -> JSONResponse:
    """Build an error JSONResponse with the X-Request-ID header stamped on it.

    Exception handlers return a response that the request_context_middleware
    never sees (the exception bypasses the middleware's response path), so we
    have to stamp the X-Request-ID here. We read it from request.state where
    the middleware stashed it; structlog contextvars would also work but are
    cleared by the middleware's `finally` block before the handler runs.
    """
    request_id = getattr(request.state, "request_id", None)
    headers = {"X-Request-ID": request_id} if request_id else None
    return JSONResponse(status_code=status_code, content={"detail": detail}, headers=headers)


# Specific handlers register before the catch-all so FastAPI can match by MRO
# (the most specific class wins). The handlers narrow the exception type they
# accept, which Starlette's ExceptionHandler alias cannot express.
app.add_exception_handler(SQLAlchemyError, cast(Any, sqlalchemy_exception_handler))
app.add_exception_handler(httpx.HTTPError, cast(Any, httpx_exception_handler))
app.add_exception_handler(pydantic.ValidationError, cast(Any, validation_exception_handler))
app.add_exception_handler(Exception, unhandled_exception_handler)


@app.middleware("http")
async def rate_limit_middleware(request: Request, call_next):
    path = request.url.path
    if request.method == "OPTIONS":
        return await call_next(request)
    # Bypass rate limiting for liveness/readiness probes and the internal
    # scheduler endpoints. Orchestrators (k8s, Render) and the scheduler may
    # legitimately call these endpoints at high frequency. Docs paths are
    # deliberately absent: they are only served in development, and where
    # served they are counted like any other request.
    if path in {
        "/health",
        "/api/v1/health",
        "/api/v1/health/live",
        "/api/v1/health/ready",
    } or path.startswith("/api/v1/internal/"):
        return await call_next(request)
    xff = request.headers.get("x-forwarded-for", "").strip()
    if xff:
        client_host = xff.split(",")[0].strip()
    else:
        client_host = (request.client.host if request.client else "unknown") or "unknown"
    bucket = app.state.rate_limits[client_host]
    now = time.monotonic()
    window = settings.rate_limit_window_seconds
    limit = settings.rate_limit_requests_per_minute
    while bucket and now - bucket[0] > window:
        bucket.popleft()
    if len(bucket) >= limit:
        retry_after = max(window - (now - bucket[0]), 1) if bucket else window
        return JSONResponse(
            status_code=429,
            content={"detail": "Too many requests"},
            headers={"Retry-After": str(int(retry_after))},
        )
    bucket.append(now)
    return await call_next(request)


# SEC-4: CORS hardening — only known origins are allowed. The
# ``allow_origin_regex`` parameter has been removed because a regex like
# ``r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$"`` can match unintended
# origins (e.g. ``http://localhost.evil.com``). In production, validate
# that only known origins (frontend_url, Vercel, dev localhost) are in
# the list. The ``allow_origins`` list is explicit: no wildcards, no
# patterns.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        settings.frontend_url,
        "https://convocaradar-web.vercel.app",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:3001",
        "http://127.0.0.1:3001",
        "http://localhost:3002",
        "http://127.0.0.1:3002",
        "http://localhost:3004",
        "http://127.0.0.1:3004",
        "http://localhost:3006",
        "http://127.0.0.1:3006",
    ],
    allow_credentials=True,
    # SEC-REMEDIATION-T3: explicit methods/headers, never "*". Mirrors what
    # apps/web/lib/api.ts actually sends (JSON + X-CSRF-Protection, legacy
    # Bearer in non-prod). QUERY is not used by any client — dropped.
    allow_methods=["DELETE", "GET", "HEAD", "OPTIONS", "PATCH", "POST", "PUT"],
    allow_headers=["authorization", "content-type", "x-csrf-protection"],
)


def _csp_header() -> str:
    """Build the Content-Security-Policy from settings (SEC-REMEDIATION-T3).

    No hardcoded cloud domains: allowed hosts derive from FRONTEND_URL /
    BACKEND_URL so each deployment (local, cloud, university VM) gets a
    matching policy. Operators extend coverage by changing those two
    settings — never code.
    """
    front = get_settings().frontend_url.rstrip("/")
    back = get_settings().backend_url.rstrip("/")
    origins = " ".join(dict.fromkeys(o for o in (front, back) if o))
    return (
        "default-src 'self'; "
        f"script-src 'self' 'unsafe-inline' {origins}; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: https:; "
        f"connect-src 'self' {origins}; "
        "frame-ancestors 'none'"
    )


# Security headers middleware. Runs after every response so headers are
# present even when an exception handler short-circuits the other middleware.
@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    response = await call_next(request)
    response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    # CSP derived from settings (SEC-REMEDIATION-T3) — no hardcoded domains.
    response.headers["Content-Security-Policy"] = _csp_header()
    return response


@app.get("/health")
def health() -> dict[str, str]:
    """Unversioned liveness probe. Returns 200 as long as the process is up."""
    return {"status": "ok", "service": "convocaradar-api"}


def _check_database() -> bool:
    """Run a trivial SELECT against the engine. Returns True on success."""
    from sqlalchemy import text

    from app.db.session import engine

    with engine.connect() as connection:
        connection.execute(text("SELECT 1"))
    return True


def _readiness_response() -> JSONResponse:
    """Build the readiness response — 200 when DB is reachable, 503 otherwise."""
    try:
        if _check_database():
            return JSONResponse(
                status_code=200,
                content={"status": "ok", "database": "reachable"},
            )
    except SQLAlchemyError:
        struct_logger.warning("healthcheck_db_unreachable")
    return JSONResponse(
        status_code=503,
        content={"status": "degraded", "database": "unreachable"},
    )


@app.get("/api/v1/health")
def health_v1() -> JSONResponse:
    """Readiness probe with a database connectivity check.

    Use this for k8s readinessProbe and the Render healthCheckPath: when the
    DB is down, we want the orchestrator to stop routing traffic to this
    instance until it recovers. The body shape is stable so existing
    monitoring keeps working.
    """
    return _readiness_response()


@app.get("/api/v1/health/live")
def health_v1_live() -> dict[str, str]:
    """Liveness probe — 200 as long as the process is up.

    Does NOT touch the database. Use this for k8s livenessProbe: a process
    that can answer this endpoint is alive; the orchestrator should not kill
    it just because Postgres is having a bad day.
    """
    return health()


@app.get("/api/v1/health/ready")
def health_v1_ready() -> JSONResponse:
    """Alias for /api/v1/health with explicit 'ready' naming for k8s."""
    return _readiness_response()


@app.get("/api/v1/health/sources")
def health_sources_summary() -> dict:
    """Public summary of source health (no auth required)."""
    from sqlalchemy import func, select

    from app.db.session import SessionLocal
    from app.models import Source

    db = SessionLocal()
    try:
        total = db.scalar(select(func.count(Source.id))) or 0
        enabled = db.scalar(select(func.count(Source.id)).where(Source.enabled.is_(True))) or 0
        with_tier = db.scalar(select(func.count(Source.id)).where(Source.tier.isnot(None))) or 0
        tiers = {}
        for row in db.execute(
            select(Source.tier, func.count(Source.id))
            .where(Source.tier.isnot(None))
            .group_by(Source.tier)
        ):
            tiers[row[0]] = row[1]
        return {
            "total": total,
            "enabled": enabled,
            "tiered": with_tier,
            "tiers": tiers,
            "status": "ok",
        }
    finally:
        db.close()


@app.get("/metrics")
def metrics() -> dict:
    """Lightweight Prometheus-style metrics (structlog counters + histogram).

    Besides the in-memory scrape counters, exposes three persistent sweep
    gauges recomputed from the DB on every call (see
    ``app.scraper.metrics.compute_sweep_gauges``): ``due_queue_depth``,
    ``sweep_lag_seconds`` and ``pending_alerts`` — plus two in-memory T3
    sweep-cycle gauges: ``sweep_duration_seconds`` (last tick duration,
    ``None`` until the first tick completes in this process) and
    ``sweep_overrun`` (1 when the last cycle outlasted
    ``scheduler_interval_seconds``, else 0).

    Degraded contract (same spirit as ``/api/v1/health/ready`` → 503):
    when the database is unreachable the endpoint still responds with the
    in-memory snapshot and ``None`` gauges instead of raising 500.
    The T3 in-memory gauges survive degradation (they never needed the DB).
    """
    from sqlalchemy import func, select
    from sqlalchemy.exc import SQLAlchemyError

    from app.db.session import SessionLocal
    from app.models import SourceRun

    try:
        db = SessionLocal()
        try:
            total_runs = db.scalar(select(func.count(SourceRun.id))) or 0
            success = (
                db.scalar(select(func.count(SourceRun.id)).where(SourceRun.status == "success"))
                or 0
            )
            degraded = (
                db.scalar(select(func.count(SourceRun.id)).where(SourceRun.status == "degraded"))
                or 0
            )
            failed = (
                db.scalar(select(func.count(SourceRun.id)).where(SourceRun.status == "failed")) or 0
            )
            # Ticks skipped by the DOM fingerprint: healthy monitoring runs that
            # produced no items. Additive gauge so ``success`` stays interpretable
            # after those ticks stopped being recorded as ``success``.
            skipped = (
                db.scalar(select(func.count(SourceRun.id)).where(SourceRun.status == "skipped"))
                or 0
            )
            base: dict[str, object] = {
                "total_runs": total_runs,
                "success": success,
                "degraded": degraded,
                "failed": failed,
                "skipped": skipped,
            }
            from app.scraper.metrics import compute_sweep_gauges, snapshot, sweep_overrun

            base.update(compute_sweep_gauges(db))
            base["database"] = "reachable"
            base["sweep_duration_seconds"] = snapshot().get("sweep_duration_seconds")
            base["sweep_overrun"] = sweep_overrun(
                interval_seconds=settings.scheduler_interval_seconds
            )
            try:
                snap = snapshot()
                base.update(
                    {
                        "scrape_duration_p50": snap["scrape_duration_p50"],
                        "scrape_duration_p95": snap["scrape_duration_p95"],
                        "scrape_duration_avg": snap["scrape_duration_avg"],
                        "scrape_duration_count": snap["scrape_duration_count"],
                        "items_found_total": snap["items_found_total"],
                        "scrapes_total": snap["scrapes_total"],
                        "errors_total": snap["errors_total"],
                        "health_gauges": snap["health_gauges"],
                        "funding_coverage": snap.get("funding_coverage", {}),
                        "close_coverage": snap.get("close_coverage", {}),
                        "open_coverage": snap.get("open_coverage", {}),
                        "funding_parsed_total": snap.get("funding_parsed_total", 0),
                        "close_extracted_total": snap.get("close_extracted_total", 0),
                        "open_extracted_total": snap.get("open_extracted_total", 0),
                        "per_source_extraction": snap.get("per_source_extraction", {}),
                    }
                )
            except Exception:
                pass
            return base
        finally:
            db.close()
    except SQLAlchemyError as exc:
        struct_logger.warning("metrics_db_unreachable", error=str(exc))
        # Degraded contract: a 503 response, not the dict payload. The handler is
        # declared ``-> dict`` so FastAPI keeps the plain-dict response model.
        return cast(dict, JSONResponse(status_code=503, content=_degraded_metrics_snapshot()))


def _degraded_metrics_snapshot() -> dict:
    """In-memory-only /metrics body for when the DB is unreachable (503)."""
    try:
        from app.scraper.metrics import snapshot

        snap = snapshot()
    except Exception:
        snap = {}
    body: dict = {
        "status": "degraded",
        "database": "unreachable",
        "due_queue_depth": None,
        "sweep_lag_seconds": None,
        "pending_alerts": None,
    }
    body.update(snap)
    # T3 gauges are in-memory: still meaningful on the degraded path.
    if "sweep_duration_seconds" not in body:
        body["sweep_duration_seconds"] = None
    try:
        from app.scraper.metrics import sweep_overrun

        body["sweep_overrun"] = sweep_overrun(interval_seconds=settings.scheduler_interval_seconds)
    except Exception:
        body["sweep_overrun"] = 0
    return body


app.include_router(api_router)
