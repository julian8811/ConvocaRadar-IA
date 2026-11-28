"""Inline scraper runner — extracted from app.services.

Phase 1: pure extraction of scraping lifecycle. No Redis, no Celery.
Phase 2 (PR2): updated to track progress after each lifecycle phase.
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Sequence
from collections import Counter
from datetime import UTC, datetime

import structlog
from sqlalchemy import select
import time

from app.core.config import get_settings
from app.models import Source, SourceRun, Task

_struct_logger = structlog.get_logger(__name__)
from app.schemas import OpportunityCreate
from app.scraper.dom_monitor import compute_listing_hash
from app.scraper.errors import ErrorType, classify_error
from app.scraper.reconcile import archive_unseen_opportunities
from app.scraper.pending import (
    PENDING_DRAIN_SECONDS,
    drain_pending,
    enqueue_pending,
)
from app.services import (
    candidate_external_id,
    create_opportunity,
    create_source_health_alert,
    is_noise_payload,
    validate_source_url,
)
from app.services.quarantine import (
    QUARANTINE_CAP_PER_RUN,
    classify_validation_reason,
    quarantine_entry,
)
from app.services.scoring import (
    should_auto_pause,
    update_consecutive_empty_runs,
)

# Batch enrichment wiring — extracted for S2 p95 (chunks 20 LLM / 32 embedding, LRU256)
try:
    from app.core.ai import extract_opportunities_structured_batch
except Exception:  # pragma: no cover
    extract_opportunities_structured_batch = None  # type: ignore

try:
    from app.services.embeddings import build_embeddings_batch
except Exception:  # pragma: no cover
    build_embeddings_batch = None  # type: ignore

# Phases tracked in run.progress
PROGRESS_STEPS = ["fetch", "parse", "persist"]

# ── Persist bounds (ascun/novo ~90s TimeoutError evidence) ────────────────
# Per-candidate persist cost is serial: up to 2 HEAD url-checks (5s timeout
# each) + one gateway embedding call (~2s observed in prod) + a possible
# LLM enrich. Hundreds of WP candidates (ascun ~9 pages x100, novo dozens)
# blow scraping_max_source_seconds. Bounds, in application order:
#  1. fetch-side page caps per source (factory _wordpress_connector) and the
#     existing parse cap (candidates[:200]) shrink the persist input;
#  2. PERSIST_MAX_ITEMS_PER_RUN truncates absurd inputs with a visible skip;
#  3. the timebox (deadline = remaining budget - reserve) stops the loop
#     early so the run completes with what was persisted instead of dying
#     with TimeoutError -> failed and 0 items.
# Budget math: 50 items x ~2s ~= 100s worst-case cold, but the timebox binds
# first in slow environments (remaining - 5s reserve); the count cap only
# binds when items are cheap. Both paths log a "persist capped" entry.
PERSIST_MAX_ITEMS_PER_RUN = 50
PERSIST_TIME_RESERVE_SECONDS = 5.0
# Floor for the per-item persist await: an item started just before the
# deadline still gets a minimal chance to finish fast work (a 50ms write
# straddling the boundary completes instead of failing). Bounded and
# covered by PERSIST_TIME_RESERVE_SECONDS, so the outer wait_for(remaining)
# in run_source_inline can never fire because of one item.
PERSIST_MIN_ITEM_SECONDS = 2.0
#: Bytes minimos de pagina para considerar que "no extrajo nada" es una falla
#: estructural de selector y no una pagina vacia o bloqueada. Mismo criterio
#: que la auditoria de scraping (fetch vivo >= 20 KB).
SELECTOR_FAILURE_MIN_CONTENT_BYTES = 20_000
URL_CHECK_WARMUP_CONCURRENCY = 16
URL_CHECK_WARMUP_TIMEOUT_SECONDS = 15.0


async def _warm_url_cache(urls: Sequence[str | None], *, deadline: float | None = None) -> None:
    """Best-effort concurrent pre-flight of persist url-checks.

    Calls the same ``async_url_is_reachable`` (same 24h TTL cache) the
    serial persist loop uses, just earlier and concurrently, so N serial
    HEADs become one bounded wave. Any failure is swallowed: the serial
    loop re-checks through the cache-or-fresh path regardless, so
    semantics are identical with or without the warmup.

    ``deadline`` is the persist ``time.monotonic()`` instant. The wave is
    sized from the budget it actually has — ``max(WARMUP_FLOOR, half of the
    remaining budget)``, never past the deadline — instead of the flat
    ``URL_CHECK_WARMUP_TIMEOUT_SECONDS`` window. Measured (TED-shape: 70
    distinct URLs, 5s/probe, 16 slots): the flat 15s cap probed 32 URLs and
    left 38 to the serial loop, i.e. 190s of serial tail inside a 180s
    per-source budget. ``None`` keeps the historical fixed window.
    """
    from app.services.validation import async_url_is_reachable

    distinct = sorted({url for url in urls if url})
    if not distinct:
        return
    timeout = URL_CHECK_WARMUP_TIMEOUT_SECONDS
    if deadline is not None:
        remaining = deadline - time.monotonic()
        # Cap at half the remaining budget: the persist loop still needs its
        # own half to write what the wave resolves. Never exceed the deadline,
        # and keep the historical floor when the budget is large enough.
        timeout = max(1.0, min(max(URL_CHECK_WARMUP_TIMEOUT_SECONDS, remaining * 0.5), remaining))
    semaphore = asyncio.Semaphore(URL_CHECK_WARMUP_CONCURRENCY)

    async def _one(url: str) -> None:
        async with semaphore:
            try:
                await async_url_is_reachable(url)
            except Exception:
                pass

    try:
        await asyncio.wait_for(
            asyncio.gather(*(_one(url) for url in distinct)),
            timeout=timeout,
        )
    except Exception:
        pass


#: Confianza asignada a una convocatoria aceptada sin fecha de cierre
#: verificable. Marca la diferencia con las verificadas sin cambiar el schema.
UNVERIFIED_CONFIDENCE = 0.3


def apply_vigencia_policy(candidate) -> str | None:
    """Política de vigencia (T2 revisada 2026-11-13).

    Solo se rechaza lo que la fuente declara vencido: una ``close_date`` en el
    pasado. Una fecha **ausente o no parseable** ya no descarta la
    convocatoria: se acepta como no verificada, con ``confidence_score``
    degradado, porque el hueco es del extractor y no de la fuente.

    Evidencia (prod, 2026-11-13): novo-nordisk-grants parseaba 140 candidatos
    y 137 (98%) se descartaban por esta vía; la cuarentena mostraba 99 por el
    tope de 100 entradas por corrida.

    Returns the rejection reason for expired candidates, or None to accept.
    """
    close = candidate.close_date
    if close is None:
        candidate.confidence_score = min(
            float(candidate.confidence_score or 0.0), UNVERIFIED_CONFIDENCE
        )
        return None
    try:
        day = close.date() if isinstance(close, datetime) else close
        expired = day < datetime.now(UTC).date()
    except Exception:
        # Fecha no interpretable: mismo tratamiento que ausente.
        candidate.confidence_score = min(
            float(candidate.confidence_score or 0.0), UNVERIFIED_CONFIDENCE
        )
        return None
    if expired:
        return f"fecha de cierre pasada ({day.isoformat()})"
    return None


def _merge_connector_config(current: dict | None, updated: dict | None) -> dict | None:
    """Fold a connector's persisted state into its declarative config.

    ``get_updated_config()`` returns *state* (processed hashes, sitemap cursors).
    Assigning it directly replaced the seed's declarative keys (selectors, date
    labels) with that state, so the next construction lost its configuration.
    State wins on key collisions; everything else survives.
    """
    if updated is None:
        return current
    if not isinstance(current, dict) or not isinstance(updated, dict):
        return updated
    return {**current, **updated}


async def _scrape_candidates(
    source: Source, stats: dict[str, object] | None = None
) -> list[OpportunityCreate]:
    """Extracted from services._scrape_source_candidates.

    Fetches raw data from the source connector, parses candidates,
    filters noise, validates, and normalizes into OpportunityCreate list.

    Detail enrichment is bounded by what is LEFT of the per-source budget
    (same formula the ``wait_for`` wrapper uses), not by the flat 120s walk, so
    a slow host degrades to partial enrichment instead of spending the persist
    budget (measured: a 90s source ended with 0 items persisted). The
    signature stays ``(source, stats)``: callers and test doubles keep working.
    """
    _t0 = time.monotonic()
    from app.connectors.factory import connector_for

    connector = connector_for(
        source.key,
        source.base_url,
        source.source_type,
        entity_name=source.name,
        default_country=source.country,
        default_categories=source.category,
        connector_config=source.connector_config,
    )
    raw = await connector.fetch()
    # Fingerprint skip (captura-fingerprint): identical page ⇒ no parse.
    # The stored hash migrates transparently (one extra full scrape).
    listing_hash = compute_listing_hash(raw.content or "")
    if stats is not None:
        stats["raw_url"] = raw.url
        stats["raw_content_type"] = raw.content_type
        stats["raw_content_length"] = len(raw.content or "")
        stats["dom_hash"] = listing_hash
    if getattr(source, "dom_hash", None) is not None and source.dom_hash == listing_hash:
        if stats is not None:
            stats["dom_unchanged_skipped"] = True
        _struct_logger.info("dom_unchanged_skip", source_key=source.key)
        return []
    # B2: archivo crudo inmutable de la captura. Solo cuando el listado
    # cambió (si no, ya está archivado bajo su sha256). Best-effort y en
    # thread aparte para no bloquear el event loop con I/O de MinIO.
    try:
        from app.services.raw_archive import archive_raw

        await asyncio.to_thread(
            archive_raw,
            source_key=source.key,
            url=raw.url,
            content=raw.content or "",
            content_type=raw.content_type,
            listing_hash=listing_hash,
        )
    except Exception:
        pass
    candidates = await connector.parse(raw)
    # Persist connector state (processed_urls, last_sitemap_fetch)
    # for connectors that track incremental progress across runs.
    updated_config = getattr(connector, "get_updated_config", lambda: None)()
    if updated_config is not None:
        source.connector_config = _merge_connector_config(source.connector_config, updated_config)
    if (
        not candidates
        and not (stats is not None and stats.get("dom_unchanged_skipped"))
        and source.key
        in {
            "grants-gov",
            "grants-gov-rss",
            "grants-gov-forecast",
            "simpler-grants",
        }
    ):
        fallback_connector = connector_for(source.key, None, source.source_type)
        fallback_raw = await fallback_connector.fetch()
        fallback_candidates = await fallback_connector.parse(fallback_raw)
        if stats is not None:
            stats["fallback_raw_url"] = fallback_raw.url
            stats["fallback_raw_content_type"] = fallback_raw.content_type
            stats["fallback_raw_content_length"] = len(fallback_raw.content or "")
            stats["fallback_candidates_parsed"] = len(fallback_candidates)
        if fallback_candidates:
            connector = fallback_connector
            candidates = fallback_candidates
    if stats is not None:
        stats["candidates_parsed"] = len(candidates)
    from app.connectors.common import (
        enrich_pilot_candidates,
        fill_candidate_from_content,
        is_safe_candidate_snippet,
    )

    # E1/E4/E11 pilot detail enrichment: innpulsa / grants-gov (/minciencias
    # gated, triage pending) plus fapesp-brasil (SSR batch) and
    # developmentaid-tenders (bounded render; plain fetch is CF-blocked).
    # Bounded by extraction_detail_limit inside enrich_candidates_batch;
    # non-pilot keys pass through untouched. The walk only gets what is left
    # of the per-source budget, so detail enrichment can never become the
    # reason the persist phase finds no time.
    _settings = get_settings()
    _phase_budget = float(
        min(
            max(_settings.scraping_max_source_seconds, 30),
            int(_settings.per_connector_timeout_seconds),
        )
    )
    _enrich_budget = max(1.0, _phase_budget - (time.monotonic() - _t0))
    candidates = await enrich_pilot_candidates(source.key, candidates, budget_s=_enrich_budget)
    if stats is not None:
        stats["detail_enriched"] = sum(
            1
            for c in candidates
            if c.close_date is not None
            or c.funding_amount_raw is not None
            or c.funding_amount_value is not None
        )

    opportunities: list[OpportunityCreate] = []
    noise_rejected = 0
    validation_rejected = 0
    validation_reasons: list[str] = []
    vigencia_rejected = 0
    unverified_accepted = 0
    # T4 (fortalecer-201): quarantine — every discarded candidate is recorded
    # with its reason instead of vanishing silently. Persisted into
    # SourceRun.logs by run_source_inline (no new tables, no migration).
    quarantine: list[dict[str, object]] = []
    # Conteo SIN tope: la lista de logs está acotada a 100 entradas por
    # corrida, así que derivar totales de ella subreporta la pérdida (99
    # mostrados cuando hubo 137). El agregado va aparte.
    quarantine_counts: Counter[str] = Counter()
    for candidate in candidates:
        # Candidate-scoped snippet only — never blind list-page raw.content.
        snippet = candidate.snippet_html
        html = snippet if is_safe_candidate_snippet(snippet, candidate.official_url) else None
        candidate = fill_candidate_from_content(
            candidate,
            text=candidate.raw_text or candidate.summary,
            html=html,
            page_url=candidate.official_url,
        )
        if is_noise_payload(candidate.title, candidate.summary, candidate.raw_text):
            noise_rejected += 1
            quarantine_counts["ruido"] += 1
            if len(quarantine) < QUARANTINE_CAP_PER_RUN:
                quarantine.append(
                    quarantine_entry(
                        "ruido",
                        candidate.title or "(sin titulo)",
                        url=candidate.official_url,
                    )
                )
            continue
        validation = await connector.validate(candidate)
        # A candidate the connector itself declares closed is kept on purpose
        # (see the ``appears_closed`` branch below). The vigencia gate cannot
        # re-reject it: a closed convocatoria *always* carries a past
        # ``close_date``, so the gate silently killed the branch and no closed
        # item could ever reach the DB as closed.
        declared_closed = False
        if not validation.ok:
            reason = (validation.reason or "").lower()
            appears_closed = "closed" in reason or "cerrad" in reason
            declared_closed = appears_closed
            if not appears_closed:
                validation_rejected += 1
                _qreason = classify_validation_reason(validation.reason)
                quarantine_counts[_qreason] += 1
                if len(validation_reasons) < 5:
                    validation_reasons.append(validation.reason or "sin razon")
                if len(quarantine) < QUARANTINE_CAP_PER_RUN:
                    quarantine.append(
                        quarantine_entry(
                            _qreason,
                            candidate.title or "(sin titulo)",
                            url=candidate.official_url,
                            detail=validation.reason,
                        )
                    )
                continue
        vigencia_reason = apply_vigencia_policy(candidate)
        if vigencia_reason is not None and not declared_closed:
            # Solo fechas vencidas: la ausencia de fecha ya no descarta.
            vigencia_rejected += 1
            quarantine_counts[classify_validation_reason(vigencia_reason)] += 1
            if len(quarantine) < QUARANTINE_CAP_PER_RUN:
                quarantine.append(
                    quarantine_entry(
                        classify_validation_reason(vigencia_reason),
                        candidate.title or "(sin titulo)",
                        url=candidate.official_url,
                        detail=vigencia_reason,
                    )
                )
            continue
        if candidate.close_date is None:
            unverified_accepted += 1
        opportunities.append(
            OpportunityCreate(
                source_id=source.id,
                external_id=candidate.external_id
                or candidate_external_id(
                    source,
                    candidate.official_url,
                    candidate.title,
                    candidate.raw_text or "",
                ),
                title=candidate.title,
                entity=candidate.entity,
                country=candidate.country,
                # A region scraped from the page is more specific than the
                # source-wide default, so it wins when present.
                region=candidate.region or source.region,
                language=candidate.language,
                categories=candidate.categories,
                topics=candidate.topics,
                description=candidate.description or candidate.summary or candidate.title,
                summary=candidate.summary or candidate.title,
                raw_text=candidate.raw_text,
                official_url=candidate.official_url,
                application_url=candidate.application_url,
                open_date=candidate.open_date,
                close_date=candidate.close_date,
                funding_amount_raw=candidate.funding_amount_raw,
                funding_amount_value=candidate.funding_amount_value,
                funding_amount_currency=candidate.funding_amount_currency,
                eligible_applicants=candidate.eligible_applicants,
                requirements=candidate.requirements,
                documents_required=candidate.documents_required,
                evaluation_criteria=candidate.evaluation_criteria,
                restrictions=candidate.restrictions,
                confidence_score=candidate.confidence_score,
            )
        )
    if stats is not None:
        stats["noise_rejected"] = noise_rejected
        stats["validation_rejected"] = validation_rejected
        stats["vigencia_rejected"] = vigencia_rejected
        stats["unverified_accepted"] = unverified_accepted
        stats["validation_reasons"] = validation_reasons
        stats["opportunities_normalized"] = len(opportunities)
        stats["quarantine"] = quarantine
        stats["quarantine_counts"] = dict(quarantine_counts)
    return opportunities


async def _scrape_source_candidates_with_timeout(
    source: Source, stats: dict[str, object] | None = None
) -> list[OpportunityCreate]:
    """Extracted from services._scrape_source_candidates_with_timeout.

    Wraps _scrape_candidates with a per-source timeout.
    """
    settings = get_settings()
    timeout_seconds = max(settings.scraping_max_source_seconds, 30)
    timeout_seconds = min(timeout_seconds, int(settings.per_connector_timeout_seconds))
    try:
        return await asyncio.wait_for(_scrape_candidates(source, stats), timeout=timeout_seconds)
    except TimeoutError as exc:
        raise TimeoutError(f"Scrape for source {source.key} exceeded {timeout_seconds}s") from exc


async def _batch_enrich_bounded(
    opportunities: list[OpportunityCreate], budget_s: float
) -> list[OpportunityCreate]:
    """Run ``_batch_enrich`` inside the per-source budget.

    The batch path lives outside ``_scrape_source_candidates_with_timeout``, so
    without this wrapper enabling ``extraction_batch_enabled`` silently disabled
    the ``scraping_max_source_seconds`` guarantee (measured in production:
    85s -> 550s, plus a ``PendingRollbackError`` on the next source).

    Degrades to the un-enriched list on timeout: enrichment is an improvement,
    never a reason to lose the run.
    """
    try:
        return await asyncio.wait_for(_batch_enrich(opportunities), timeout=max(1.0, budget_s))
    except TimeoutError:
        _struct_logger.warning("batch_enrich_timeout_fallback", budget_s=round(budget_s, 1))
        return opportunities
    except Exception as exc:  # pragma: no cover — batch best-effort fallback
        _struct_logger.warning("batch_enrich_failed_fallback_serial", error=str(exc))
        return opportunities


async def _batch_enrich(
    opportunities: list[OpportunityCreate],
) -> list[OpportunityCreate]:
    """Batched enrichment for p95 — flag-gated serial vs batch.

    Flag OFF (default): serial parity via enrich_opportunity_payload per item.
    Flag ON: uses extract_opportunities_structured_batch(chunk_size=20) with LRU256
             and build_embeddings_batch (chunk 32/20) for p95 ≤4s. No N-loop.
    """
    settings = get_settings()
    if not opportunities:
        return []

    if not settings.extraction_batch_enabled:
        # Serial fallback — preserves parity, no cross-contamination
        from app.services.opportunity import enrich_opportunity_payload

        results: list[OpportunityCreate] = []
        for oc in opportunities:
            results.append(await enrich_opportunity_payload(oc))
        return results

    # Batch path: LLM extraction chunk 20 + embedding batch 32/20
    texts = [(oc.raw_text or oc.summary or oc.title or "") for oc in opportunities]

    # Embedding batch for p95 (best-effort, does not block enrichment on failure)
    if build_embeddings_batch is not None:
        try:
            await build_embeddings_batch(texts)
        except Exception:
            pass

    if extract_opportunities_structured_batch is None:
        # Fallback to serial if batch unavailable
        from app.services.opportunity import enrich_opportunity_payload

        results = []
        for oc in opportunities:
            results.append(await enrich_opportunity_payload(oc))
        return results

    extractions = await extract_opportunities_structured_batch(texts, chunk_size=20)

    # Merge extractions into OpportunityCreate copies — parser frozen (d9579f4)
    enriched: list[OpportunityCreate] = []
    for orig, ext in zip(opportunities, extractions):
        data = ext.data if hasattr(ext, "data") else {}
        merged = orig.model_dump()
        # Funding raw only if missing
        if not merged.get("funding_amount_raw") and data.get("funding_amount_raw"):
            from app.services.opportunity import _is_tr_artifact

            fr = str(data.get("funding_amount_raw") or "")
            if fr and not _is_tr_artifact(fr):
                merged["funding_amount_raw"] = fr
        # Confidence max
        try:
            merged["confidence_score"] = round(
                max(
                    float(orig.confidence_score),
                    float(data.get("confidence") or orig.confidence_score),
                ),
                2,
            )
        except Exception:
            pass
        # Title / entity / country fill if missing (ES/EN isolated per candidate)
        if not merged.get("title") or merged["title"] == "Convocatoria detectada":
            t = str(data.get("title") or "")
            if t:
                merged["title"] = t
        if not merged.get("entity") or merged["entity"] == "Entidad por validar":
            e = str(data.get("entity") or "")
            if e:
                merged["entity"] = e
        if not merged.get("country") or merged["country"] in ("Por validar", "Sin dato", ""):
            c = str(data.get("country") or "")
            if c:
                merged["country"] = c
        # Categories / topics if missing
        if not merged.get("categories"):
            cats = data.get("category") or []
            if cats:
                merged["categories"] = list(cats)
        if not merged.get("topics"):
            kws = data.get("matched_keywords") or []
            if kws:
                merged["topics"] = list(kws)
        enriched.append(OpportunityCreate(**merged))

    return enriched


#: C1 (deriva): cuántas corridas con ítems forman la línea base.
YIELD_BASELINE_RUNS = 10
#: Con menos ítems que esto la base es ruido: no se evalúa deriva.
YIELD_BASELINE_MIN_ITEMS = 5.0
#: Caída relativa que dispara la alerta (0.8 = perdió 80% o más).
YIELD_DROP_RATIO = 0.8


def _yield_baseline(db, source_id: str, *, exclude_run_id: str | None = None) -> float | None:
    """Mediana de ``items_found`` en las últimas corridas con ítems (C1)."""
    from statistics import median

    stmt = (
        select(SourceRun.items_found)
        .where(SourceRun.source_id == source_id, SourceRun.items_found > 0)
        .order_by(SourceRun.started_at.desc())
        .limit(YIELD_BASELINE_RUNS)
    )
    if exclude_run_id is not None:
        stmt = stmt.where(SourceRun.id != exclude_run_id)
    try:
        values = [int(v) for v in db.scalars(stmt).all() if v]
    except Exception:  # pragma: no cover - defensivo
        return None
    if len(values) < 3:
        return None
    return float(median(values))


def yield_drop_detected(baseline: float | None, current: int) -> bool:
    """True cuando la corrida cayó >=80% contra su propia base (C1).

    El cero no entra acá: ya lo cubren ``consecutive_empty_runs`` y
    ``selector_failures``. Esto detecta la fuente que **sigue viva pero dejó
    de rendir**, que antes pasaba invisible.
    """
    if baseline is None or baseline < YIELD_BASELINE_MIN_ITEMS:
        return False
    if current <= 0:
        return False
    # Comparar la pérdida (no el remanente) evita el error de coma flotante:
    # 100 * (1 - 0.8) == 19.999999999999996, y 20 no dispararía.
    lost = baseline - current
    return lost >= baseline * YIELD_DROP_RATIO


def _release_sqlite_write_lock(db) -> None:
    """Commit short write steps on SQLite so HTTP/LLM waits never hold the writer lock."""
    try:
        bind = getattr(db, "bind", None) or db.get_bind()
        if bind is not None and getattr(getattr(bind, "dialect", None), "name", "") == "sqlite":
            if not db.in_nested_transaction():
                db.commit()
    except Exception:
        pass


def _setup_run(db, source: Source, organization_id: str | None) -> tuple[SourceRun, Task, datetime]:
    """Create SourceRun + Task records for this scrape."""
    started_at = datetime.now(UTC).replace(tzinfo=None)
    run = SourceRun(
        source_id=source.id,
        status="running",
        started_at=started_at,
        logs=[{"level": "info", "message": "Scraping MVP started"}],
    )
    source.last_run_at = started_at
    db.add(run)
    db.flush()
    org_id = organization_id or source.organization_id
    task = Task(
        organization_id=org_id,
        source_run_id=run.id,
        task_type="scrape_source",
        provider="local",
        status="running",
        started_at=started_at,
        payload={
            "source_key": source.key,
            "base_url": source.base_url,
            "source_type": source.source_type,
        },
    )
    db.add(task)
    db.flush()
    return run, task, started_at


async def _persist_opportunities(
    db,
    run: SourceRun,
    opportunities: list[OpportunityCreate],
    organization_id: str | None,
    *,
    deadline: float | None = None,
) -> tuple[int, int, int]:
    """Persist scraped opportunities, returning (created, updated, failed).

    Uses bulk dedup preload_external_ids per source to avoid N+1, with
    clear_bulk_cache after each source batch.

    ``deadline`` is a ``time.monotonic()`` timestamp: the loop stops before
    it (leaving PERSIST_TIME_RESERVE_SECONDS for finalize/flush) and records
    the remainder as a visible ``persist capped`` skip instead of letting the
    outer ``wait_for`` raise TimeoutError. ``None`` disables the timebox
    (keeps the historical unbounded behavior for callers without a budget).
    """
    from app.services.opportunity import clear_bulk_cache, preload_external_ids

    # Preload per-source external_id sets (1 query per source)
    source_ids = {o.source_id for o in opportunities if o.source_id}
    for sid in source_ids:
        try:
            preload_external_ids(db, sid)
        except Exception:
            pass
    kept = list(opportunities)
    skip_reason: str | None = None
    # Excedentes que no se persisten en esta corrida. Ya no se descartan:
    # se encolan y se drenan en la corrida siguiente del mismo source (T5).
    overflow: list[OpportunityCreate] = []
    if len(kept) > PERSIST_MAX_ITEMS_PER_RUN:
        overflow.extend(kept[PERSIST_MAX_ITEMS_PER_RUN:])
        kept = kept[:PERSIST_MAX_ITEMS_PER_RUN]
        skip_reason = "count_cap"
    # Concurrent pre-flight of the serial url-checks below (same function,
    # same cache — best-effort, never blocks persistence on failure).
    try:
        await _warm_url_cache(
            [o.official_url for o in kept] + [o.application_url for o in kept],
            deadline=deadline,
        )
    except Exception:
        pass
    created = 0
    updated = 0
    failed_items = 0
    deferred_timeouts = 0
    # Filas ya vistas en ESTA corrida. Un candidato que colapsa sobre una fila
    # creada hace un instante es un duplicado intra-run, no un alta nueva: sin
    # este set, `items_created` sobrecuenta (5,9x medido en prod, 2026-11).
    seen_row_ids: set[str] = set()

    def _quarantine_count() -> int:
        return sum(
            1
            for log in run.logs or []
            if isinstance(log, dict) and log.get("level") == "quarantine"
        )

    persist_counts: Counter[str] = Counter()

    def _record_quarantine(entry: dict[str, object]) -> None:
        # Conteo sin tope (ver quarantine_counts en la fase scrape): la lista
        # se acota para no inflar la fila, el agregado no.
        persist_counts[str(entry.get("reason") or "error")] += 1
        # Same cap as the scrape phase: quarantine is observability, it must
        # never bloat the run row or slow the sweep.
        if _quarantine_count() < QUARANTINE_CAP_PER_RUN:
            run.logs = [*run.logs, entry]

    for index, opportunity_data in enumerate(kept):
        if deadline is not None and time.monotonic() >= deadline:
            skip_reason = "time_budget"
            overflow.extend(kept[index:])
            break
        try:
            had_url = bool(opportunity_data.official_url)
            opportunity_result = create_opportunity(
                db, opportunity_data, organization_id=organization_id
            )
            if inspect.isawaitable(opportunity_result):
                if deadline is not None:
                    # One slow item (serial LLM enrich at llm_timeout 45s
                    # + 2x HEAD url-check + gateway embedding) must never
                    # consume more than the remaining persist budget: the
                    # loop-top deadline check alone cannot stop an already
                    # started item, and the outer wait_for(remaining) would
                    # then raise TimeoutError -> failed run with 0 items
                    # (ascun/cost ~90s evidence). Clip the single await to
                    # the remainder; on timeout the generic handler below
                    # records the item as failed and the loop moves on.
                    item_timeout = deadline - time.monotonic()
                    if item_timeout <= 0:
                        skip_reason = "time_budget"
                        overflow.extend(kept[index:])
                        break
                    opportunity = await asyncio.wait_for(
                        opportunity_result,
                        timeout=max(item_timeout, PERSIST_MIN_ITEM_SECONDS),
                    )
                else:
                    opportunity = await opportunity_result
            else:
                opportunity = opportunity_result
            row_id = getattr(opportunity, "id", None)
            seen_in_run = row_id is not None and row_id in seen_row_ids
            if row_id is not None:
                seen_row_ids.add(row_id)
            if not seen_in_run and opportunity.first_seen_at == opportunity.last_seen_at:
                created += 1
            else:
                # T4: merged duplicate — the candidate matched a known
                # opportunity (or one already created earlier in this same run)
                # and was folded into it instead of creating a new row. Visible
                # in GET /sources/{id}/quarantine.
                updated += 1
                _record_quarantine(
                    quarantine_entry(
                        "duplicado",
                        getattr(opportunity_data, "title", "") or "(sin titulo)",
                        url=getattr(opportunity_data, "official_url", None),
                        detail=f"merged into opportunity {opportunity.id}",
                    )
                )
            if had_url and not opportunity.official_url:
                # T4: URL muerta — create_opportunity nulled an unreachable
                # official_url instead of dropping the candidate.
                _record_quarantine(
                    quarantine_entry(
                        "url_muerta",
                        getattr(opportunity_data, "title", "") or "(sin titulo)",
                        url=getattr(opportunity_data, "official_url", None),
                        detail="official_url unreachable, stored as null",
                    )
                )
        except TimeoutError:
            # Transient budget clip (per-item wait_for or the enrichment
            # timeout): the candidate is valid, so keep it in the T5 queue for
            # the source's next run instead of counting it as a persistence
            # failure. Production evidence (2026-11-22): 486 items/7d lost this
            # way with an empty error string, concentrated in 51 sources.
            deferred_timeouts += 1
            overflow.append(opportunity_data)
            run.logs.append(
                {
                    "level": "info",
                    "message": "Candidate deferred after persist timeout",
                    "title": getattr(opportunity_data, "title", ""),
                }
            )
        except Exception as exc:
            failed_items += 1
            message = str(exc)
            run.logs.append(
                {
                    "level": "warning",
                    "message": "Candidate skipped during local persistence",
                    "title": getattr(opportunity_data, "title", ""),
                    "error": message,
                }
            )
            # T4: noise rejections raised by create_opportunity (post-enrichment)
            # also land in quarantine with their reason.
            reason = (
                "ruido" if "noise" in message.lower() or "ruido" in message.lower() else "error"
            )
            _record_quarantine(
                quarantine_entry(
                    reason,
                    getattr(opportunity_data, "title", "") or "(sin titulo)",
                    url=getattr(opportunity_data, "official_url", None),
                    detail=message[:200],
                )
            )
        _release_sqlite_write_lock(db)
    # Clear per-source bulk caches so next source starts fresh
    try:
        clear_bulk_cache()
    except Exception:
        pass
    # T5: el excedente ya no se descarta — se encola y se drena en la corrida
    # siguiente del mismo source. Con ~16 excedentes medios por corrida capada
    # y drenaje de 50, el backlog crece en negativo.
    if persist_counts:
        run.logs = [
            *run.logs,
            {
                "level": "info",
                "message": "quarantine totals",
                "phase": "persist",
                "counts": dict(persist_counts),
            },
        ]
    queued = 0
    deferred_reason = skip_reason or ("item_timeout" if deferred_timeouts else "count_cap")
    if overflow:
        source_id = next((o.source_id for o in opportunities if o.source_id), None)
        try:
            queued = enqueue_pending(
                db,
                source_id=source_id,
                organization_id=organization_id,
                candidates=overflow,
                reason=deferred_reason,
            )
        except Exception as exc:  # pragma: no cover - la cola nunca rompe la corrida
            _struct_logger.warning("pending_enqueue_failed", error=str(exc))
    skipped = len(overflow)
    if skipped > 0:
        run.logs = [
            *run.logs,
            {
                "level": "info",
                "message": "persist capped",
                "reason": deferred_reason,
                "items_persisted": created + updated,
                "items_skipped": skipped,
                "items_queued": queued,
                "deferred_timeouts": deferred_timeouts,
            },
        ]
    return created, updated, failed_items


def _finalize_run(
    db,
    run: SourceRun,
    task: Task,
    source: Source,
    opportunities: list[OpportunityCreate],
    created: int,
    updated: int,
    failed_items: int,
    scrape_stats: dict[str, object],
) -> None:
    """Update SourceRun, Task, and Source with final status after successful scrape."""
    finished_at = datetime.now(UTC).replace(tzinfo=None)
    # Fingerprint skip: identical page is a healthy monitoring tick, not
    # degradation — there is simply nothing new. It also refreshes
    # last_success_at so steadily static sources don't drift stale.
    # The status is explicit (``skipped``) instead of ``success`` with
    # ``items_found=0``: a tick that measured nothing must not look like a
    # run that found nothing, or the health averages read it as an empty run.
    skipped_unchanged = bool(scrape_stats.get("dom_unchanged_skipped"))
    if skipped_unchanged:
        run.status = "skipped"
    elif len(opportunities) > 0:
        run.status = "success"
    else:
        run.status = "degraded"
    run.finished_at = finished_at
    run.items_found = len(opportunities)
    run.items_created = created
    run.items_updated = updated
    run.items_failed = failed_items
    run.logs = [
        *run.logs,
        {"level": "info", "message": "Local connector executed", "task_id": task.id},
        {"level": "info", "message": "Connector diagnostics", **scrape_stats},
        {
            "level": "info",
            "message": "Candidates normalized",
            "items_found": len(opportunities),
            "items_failed": failed_items,
        },
    ]
    if skipped_unchanged:
        run.logs = [
            *run.logs,
            {"level": "info", "message": "DOM unchanged since last scrape, parse skipped"},
        ]
    task.status = run.status
    task.finished_at = finished_at
    task.result = {
        "items_found": len(opportunities),
        "items_created": created,
        "items_updated": updated,
    }
    if len(opportunities) > 0 or skipped_unchanged:
        source.last_success_at = finished_at
        source.last_error = None
    if len(opportunities) == 0 and not skipped_unchanged:
        create_source_health_alert(
            db,
            source,
            reason="no se detectaron oportunidades nuevas en la ultima corrida",
        )
    # Track consecutive empty runs and auto-pause.
    # "Vacio" = el parser no extrajo NADA, no "no se persistio nada": los
    # rechazos por politica (validacion, vigencia) ocurren aguas abajo y no
    # son culpa de la fuente. Un tick con la pagina identica (fingerprint) es
    # saludable: se resetea en vez de acumular.
    _parsed = scrape_stats.get("candidates_parsed")
    _extracted = _parsed if isinstance(_parsed, int) else len(opportunities)
    if skipped_unchanged:
        source.consecutive_empty_runs = 0
    else:
        source.consecutive_empty_runs = update_consecutive_empty_runs(
            items_found=_extracted,
            current_count=source.consecutive_empty_runs or 0,
        )
    if should_auto_pause(source.consecutive_empty_runs):
        source.auto_paused = True
        run.logs.append(
            {
                "level": "warn",
                "message": f"Source auto-paused after {source.consecutive_empty_runs} consecutive empty runs",
            }
        )
    # Track selector failures and auto-pause.
    # Falla de selector = se bajo una pagina con contenido real y el parser no
    # extrajo nada. Rechazos por politica o paginas vacias NO lo son: contarlos
    # asi fue lo que auto-pauso la flota entera en 2026-10.
    _content_bytes = scrape_stats.get("raw_content_length")
    selector_broken = (
        not skipped_unchanged
        and isinstance(_parsed, int)
        and _parsed == 0
        and isinstance(_content_bytes, (int, float))
        and _content_bytes >= SELECTOR_FAILURE_MIN_CONTENT_BYTES
    )
    if selector_broken:
        source.selector_failures = (source.selector_failures or 0) + 1
    else:
        source.selector_failures = 0
    # C1: deriva de rendimiento. Una fuente viva que cae >=80% contra su
    # mediana histórica antes pasaba invisible (solo se detectaba el cero).
    if not skipped_unchanged:
        _baseline = _yield_baseline(db, source.id, exclude_run_id=getattr(run, "id", None))
        _current = len(opportunities)
        if _baseline is not None and yield_drop_detected(_baseline, _current):
            _drop = round((1 - _current / _baseline) * 100, 1)
            run.logs.append(
                {
                    "level": "warn",
                    "message": "yield drop",
                    "baseline": round(_baseline, 1),
                    "current": _current,
                    "drop_pct": _drop,
                }
            )
            create_source_health_alert(
                db,
                source,
                reason=f"caida de rendimiento: {_current} items vs base {_baseline:.0f} ({_drop}%)",
            )
    if (source.selector_failures or 0) >= 5:
        source.auto_paused = True
        run.logs.append(
            {
                "level": "warn",
                "message": f"Source auto-paused after {source.selector_failures} consecutive selector failures",
            }
        )
    db.flush()


def _handle_run_error(
    db,
    run: SourceRun,
    task: Task,
    source: Source,
    exc: Exception,
) -> None:
    """Update run/task/source on scrape error."""
    finished_at = datetime.now(UTC).replace(tzinfo=None)
    error_type = classify_error(exc)
    error_message = str(exc).strip() or f"{type(exc).__name__}: ejecución interrumpida"
    error_type_value = error_type.value
    run.status = "degraded" if error_type == ErrorType.PARSE else "failed"
    run.finished_at = finished_at
    run.items_failed = 1
    run.error_message = error_message
    run.logs = [
        *run.logs,
        {"level": "error", "message": error_message, "error_type": error_type_value},
    ]
    task.status = run.status
    task.finished_at = finished_at
    task.error_message = error_message
    task.result = {"items_failed": 1}
    source.last_error = error_message
    if error_type not in (ErrorType.TIMEOUT, ErrorType.NETWORK):
        create_source_health_alert(db, source, reason=error_message)
    # Auto-pause counters must increment also on timeout/network failures (failed category)
    source.consecutive_empty_runs = update_consecutive_empty_runs(
        items_found=0,
        current_count=source.consecutive_empty_runs or 0,
    )
    if should_auto_pause(source.consecutive_empty_runs):
        source.auto_paused = True
        run.logs.append(
            {
                "level": "warn",
                "message": f"Source auto-paused after {source.consecutive_empty_runs} consecutive empty runs (error)",
            }
        )
    source.selector_failures = (source.selector_failures or 0) + 1
    if (source.selector_failures or 0) >= 5:
        source.auto_paused = True
        run.logs.append(
            {
                "level": "warn",
                "message": f"Source auto-paused after {source.selector_failures} consecutive selector failures (error)",
            }
        )
    db.flush()


async def run_source_inline(db, source: Source, organization_id: str | None = None) -> SourceRun:
    """Scrape a source, persist opportunities, and return the SourceRun.

    Orchestrates: setup → scrape → persist → finalize (or error handling).
    """
    _t0 = time.monotonic()
    run, task, _started_at = _setup_run(db, source, organization_id)
    _release_sqlite_write_lock(db)
    # T5: drenar el backlog ANTES de scrapear. Si el source vuelve a capar,
    # el excedente de ayer no queda detrás del de hoy para siempre.
    try:
        d_created, d_updated, d_failed = await drain_pending(
            db,
            source=source,
            organization_id=organization_id,
            deadline=time.monotonic() + PENDING_DRAIN_SECONDS,
        )
        if d_created or d_updated or d_failed:
            run.logs = [
                *run.logs,
                {
                    "level": "info",
                    "message": "pending drained",
                    "created": d_created,
                    "updated": d_updated,
                    "failed": d_failed,
                },
            ]
    except Exception as exc:  # pragma: no cover - el drenaje nunca rompe la corrida
        _struct_logger.warning("pending_drain_failed", source_key=source.key, error=str(exc))
    _release_sqlite_write_lock(db)
    try:
        validate_source_url(source)
        scrape_stats: dict[str, object] = {}
        opportunities = await _scrape_source_candidates_with_timeout(source, scrape_stats)

        _update_dom_hash(source, run, scrape_stats)
        # T4: scrape-phase quarantine (ruido/validacion) joins the run logs
        # here so _finalize_run's `*run.logs` spread carries it forward.
        scrape_quarantine = scrape_stats.get("quarantine") or []
        _qcounts = scrape_stats.get("quarantine_counts")
        if isinstance(_qcounts, dict) and _qcounts:
            run.logs = [
                *run.logs,
                {
                    "level": "info",
                    "message": "quarantine totals",
                    "phase": "scrape",
                    "counts": dict(_qcounts),
                },
            ]
        if not isinstance(scrape_quarantine, list):
            scrape_quarantine = []
        if scrape_quarantine:
            run.logs = [
                *run.logs,
                *(entry for entry in scrape_quarantine if isinstance(entry, dict)),
            ]
        items_parsed = scrape_stats.get("candidates_parsed")
        if isinstance(items_parsed, int):
            source.last_item_count = items_parsed
        # S2 batch enrichment — flag-gated, chunks 20/32 LRU256, removes serial N-loop.
        # Acotado por el mismo presupuesto por fuente que el scrape: esta llamada
        # vive FUERA de `_scrape_source_candidates_with_timeout`, así que sin este
        # techo prender el flag desactivaba la garantía de presupuesto (medido en
        # producción: 85s -> 550s y PendingRollbackError en la fuente siguiente).
        if get_settings().extraction_batch_enabled and opportunities:
            _elapsed = (datetime.now(UTC).replace(tzinfo=None) - _started_at).total_seconds()
            opportunities = await _batch_enrich_bounded(
                opportunities,
                max(1.0, get_settings().scraping_max_source_seconds - _elapsed),
            )
        _set_progress(run, {"fetch": _now(), "parse": _now()})
        db.flush()
        _release_sqlite_write_lock(db)

        elapsed = (datetime.now(UTC).replace(tzinfo=None) - _started_at).total_seconds()
        remaining = max(1.0, get_settings().scraping_max_source_seconds - elapsed)
        # Timebox persist to the remaining budget minus a reserve for
        # finalize/flush, so slow sources complete with partial items
        # instead of dying with TimeoutError (ascun/novo ~90s evidence).
        persist_deadline = time.monotonic() + max(1.0, remaining - PERSIST_TIME_RESERVE_SECONDS)
        created, updated, failed = await asyncio.wait_for(
            _persist_opportunities(
                db, run, opportunities, organization_id, deadline=persist_deadline
            ),
            timeout=remaining,
        )
        _set_progress(run, {"persist": _now()})
        db.flush()
        _release_sqlite_write_lock(db)

        _finalize_run(db, run, task, source, opportunities, created, updated, failed, scrape_stats)
        # Reconciliación: una fila que la fuente dejó de listar no puede quedar
        # activa para siempre (41 filas SDDE, 2026-11-23). Sólo cuentan las
        # corridas exitosas; un tick con DOM sin cambios o una corrida fallida
        # no prueban que la convocatoria desapareció.
        if run.status == "success":
            try:
                archived_unseen = archive_unseen_opportunities(db, source)
            except Exception as exc:  # nunca romper la corrida por esto
                archived_unseen = 0
                _struct_logger.warning(
                    "reconcile_unseen_failed", source_key=source.key, error=str(exc)
                )
            if archived_unseen:
                run.logs = [
                    *run.logs,
                    {
                        "level": "info",
                        "message": "reconciliation archived unseen rows",
                        "archived": archived_unseen,
                    },
                ]
        _dur = time.monotonic() - _t0
        _struct_logger.info(
            "scraper_source_complete",
            source_key=source.key,
            latency_ms=int(_dur * 1000),
            items_found=len(opportunities),
            created=created,
            updated=updated,
            status=run.status,
        )
        try:
            from app.scraper.metrics import record_scrape

            record_scrape(
                source_key=source.key or source.id,
                duration_s=_dur,
                items_found=len(opportunities),
                status=run.status,
            )
        except Exception:
            pass
    except asyncio.CancelledError:
        finished_at = datetime.now(UTC).replace(tzinfo=None)
        run.status = "failed"
        run.finished_at = finished_at
        run.error_message = "Scrape cancelled (shutdown or timeout)"
        run.logs = [
            *run.logs,
            {"level": "error", "message": "Scrape cancelled", "error_type": "TIMEOUT"},
        ]
        task.status = "failed"
        task.finished_at = finished_at
        task.error_message = "Scrape cancelled"
        source.last_error = "Scrape cancelled"
        raise
    except Exception as exc:
        _handle_run_error(db, run, task, source, exc)
        _dur2 = time.monotonic() - _t0
        _struct_logger.warning(
            "scraper_source_error",
            source_key=source.key,
            latency_ms=int(_dur2 * 1000),
            error=str(exc),
            status=run.status,
        )
        try:
            from app.scraper.metrics import record_scrape

            record_scrape(
                source_key=source.key or source.id,
                duration_s=_dur2,
                items_found=0,
                status=run.status,
            )
        except Exception:
            pass
    return run


def _now() -> str:
    """Return current UTC datetime as ISO string."""
    return datetime.now(UTC).replace(tzinfo=None).isoformat()


def _set_progress(run: SourceRun, updates: dict[str, str]) -> None:
    """Update run.progress with the given key/value pairs.

    Merges the updates into the existing progress dict (or creates one).
    Each key is a lifecycle phase name; each value is an ISO datetime string.
    """
    current = dict(run.progress or {})
    current.update(updates)
    run.progress = current


def _update_dom_hash(
    source: Source,
    run: SourceRun,
    stats: dict[str, object],
) -> None:
    """Update source DOM hash from scrape stats and log changes.

    Uses ``stats["dom_hash"]`` (computed during ``_scrape_candidates``) to
    update the source's ``dom_hash``. If the hash has changed (or this is
    the first scrape), logs a structural change warning.

    Must be called after ``_scrape_source_candidates_with_timeout`` and
    before ``db.flush()`` so the changes to ``source`` are persisted.
    """
    new_hash = stats.get("dom_hash")
    if not isinstance(new_hash, str):
        return

    old_hash = source.dom_hash
    source.dom_hash = new_hash

    if old_hash is None:
        run.logs.append(
            {
                "level": "info",
                "message": "DOM hash recorded for the first time",
                "dom_hash": new_hash[:16],
            }
        )
    elif old_hash != new_hash:
        source.dom_hash_changed_at = datetime.now(UTC).replace(tzinfo=None)
        run.logs.append(
            {
                "level": "warn",
                "message": "DOM hash changed — page structure may have changed",
                "old_hash_prefix": old_hash[:16],
                "new_hash_prefix": new_hash[:16],
            }
        )
