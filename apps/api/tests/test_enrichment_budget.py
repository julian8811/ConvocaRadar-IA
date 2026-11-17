"""Enrichment inside the per-source budget — measured, not assumed.

Prod evidence (server, 2026-11): sources with many candidates do not reach
persistence inside ``scraping_max_source_seconds=180`` (UNGM 30 candidates ->
2 created in 85s; TED 68 -> 1 created in 175.2s; AfDB 18 -> 0 created). Two
measured causes live in the code this module pins:

1. ``runner._warm_url_cache`` gave the concurrent url-check wave a flat 15s
   cap with 16 slots. A source whose hosts take 5-10s per probe (WAF 405 ->
   GET -> 405, TED/UNGM) leaves most URLs uncached, and the serial persist
   loop then re-probes them one by one: 70 URLs cost 205s measured, of which
   190s is serial tail inside the per-source budget.
2. ``common.enrich_candidates_batch`` walked detail pages strictly serially
   and used a flat 120s cap regardless of the real remaining budget, so a
   90s source could spend its whole budget in a detail walk that the outer
   ``wait_for`` then killed (0 items persisted).

Contracts under test
--------------------
- The warm wave is deadline aware: it never runs past the persist deadline it
  was given, and it uses the remaining budget instead of a fixed 15s. Without
  a deadline it keeps the previous behaviour.
- The detail walk fetches a host's pages concurrently up to that host's
  ``domain_budget`` slot count and never above it (no "Domain budget
  exhausted" denials), preserving result order and the pilot fetch cap.
- The detail walk stops *starting* fetches once the remaining budget cannot
  pay for one more page, returning partial enrichment instead of overrunning.
- Quality is gap-fill only: a ``close_date`` or ``funding_amount_raw`` that
  arrived in the listing is never dropped or overwritten.

All tests use the production code path with the transport stubbed
(``app.connectors.common.fetch_httpx_text`` / validation's url-check); no
network, no DB.
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime
from typing import Any, cast

import pytest

_DETAIL_HTML = """<html><body>
  <h1 class="name">Convocatoria de Ciencia 2026</h1>
  <div class="content">
    <p>Apertura: 1 de agosto de 2026</p>
    <p>Fecha de cierre: 30 de diciembre de 2026</p>
    <p>Presupuesto: USD 500,000</p>
    <p>El proyecto busca fortalecer capacidades institucionales de investigacion.</p>
  </div>
</body></html>"""

_OTHER_DETAIL_HTML = """<html><body>
  <h1 class="name">Otra convocatoria</h1>
  <div class="content">
    <p>Fecha de cierre: 1 de marzo de 2027</p>
    <p>Presupuesto: USD 999,000</p>
    <p>Texto de la ficha que nunca debe pisar un dato ya extraido del listado.</p>
  </div>
</body></html>"""


@pytest.fixture(autouse=True)
def _fresh_detail_extraction_cache():
    """The extraction cache is process-wide by design; every test starts cold."""
    import app.connectors.common as common

    common.clear_detail_extraction_cache()
    yield
    common.clear_detail_extraction_cache()


def _candidate(index: int, *, host: str = "example.com", dated: bool = False):
    from app.connectors.base import OpportunityCandidate

    return OpportunityCandidate(
        title=f"Convocatoria {index}",
        entity="Entidad",
        country="Colombia",
        official_url=f"https://{host}/convocatorias/{index}",
        summary=f"Convocatoria {index} para fortalecer capacidades",
        raw_text=f"Convocatoria {index} para fortalecer capacidades institucionales.",
        close_date=datetime(2026, 12, 30) if dated else None,
        confidence_score=0.75,
    )


def _budget(monkeypatch, defaults: dict[str, dict[str, int]]):
    """Point the connector layer at a DomainBudgetManager with *defaults*."""
    from app.scraper.domain_budget import DomainBudgetManager

    manager = DomainBudgetManager(defaults=defaults)
    monkeypatch.setattr("app.scraper.domain_budget.get_domain_budget", lambda: manager)
    return manager


def _counting_fetch(monkeypatch, *, latency: float = 0.02, html: str = _DETAIL_HTML):
    """Stub the detail transport; returns (calls, concurrency-tracker)."""
    import app.connectors.common as common

    calls: list[str] = []
    state = {"current": 0, "peak": 0}

    async def _fake_fetch(url: str, *args, **kwargs):
        calls.append(url)
        state["current"] += 1
        state["peak"] = max(state["peak"], state["current"])
        try:
            await asyncio.sleep(latency)
        finally:
            state["current"] -= 1
        return (url, html, "text/html")

    monkeypatch.setattr(common, "fetch_httpx_text", _fake_fetch)
    return calls, state


# ── 1. Warm url-check wave is deadline aware ───────────────────────────────


async def test_warm_wave_does_not_run_past_its_deadline(monkeypatch):
    """RED: the wave must fit the persist deadline instead of a flat 15s cap.

    96 URLs x 1s at 16 slots is ~6s of work. Given a 2s deadline the wave has to
    stop at the deadline (and leave the rest to the persist loop), not run the
    fixed 15s window that produced a 190s serial tail in production.
    """
    import app.services.validation as validation
    from app.scraper import runner

    calls: list[str] = []

    async def _slow_reachable(url: str) -> bool:
        calls.append(url)
        await asyncio.sleep(1.0)
        return True

    monkeypatch.setattr(validation, "async_url_is_reachable", _slow_reachable)
    urls = [f"https://example.com/{index}" for index in range(96)]

    started = time.monotonic()
    await runner._warm_url_cache(urls, deadline=time.monotonic() + 2.0)
    elapsed = time.monotonic() - started

    assert elapsed < 3.2, f"warm wave overran its deadline: {elapsed:.2f}s"
    assert len(calls) < len(urls), "deadline must stop the wave, not drain every url"


async def test_warm_wave_without_deadline_keeps_legacy_behaviour(monkeypatch):
    """PRESERVE: callers that pass no deadline keep the old best-effort wave."""
    import app.services.validation as validation
    from app.scraper import runner

    calls: list[str] = []

    async def _reachable(url: str) -> bool:
        calls.append(url)
        return True

    monkeypatch.setattr(validation, "async_url_is_reachable", _reachable)
    urls = [f"https://example.com/{index}" for index in range(20)]

    await runner._warm_url_cache(urls)

    assert sorted(calls) == sorted(urls)


async def test_persist_hands_the_deadline_to_the_warm_wave(monkeypatch):
    """RED: the persist loop must pass its deadline so the wave can size itself."""
    from types import SimpleNamespace

    from app.scraper import runner
    from app.schemas import OpportunityCreate

    seen: dict[str, object] = {}

    async def _capture(urls, *, deadline=None):
        seen["deadline"] = deadline

    async def _create(db, data, organization_id=None):
        now = datetime.now(tz=None)
        return SimpleNamespace(
            id=data.title, first_seen_at=now, last_seen_at=now, official_url=data.official_url
        )

    monkeypatch.setattr(runner, "_warm_url_cache", _capture)
    monkeypatch.setattr(runner, "create_opportunity", _create)
    monkeypatch.setattr(runner, "preload_external_ids", lambda *a, **k: set(), raising=False)

    items = [
        OpportunityCreate(
            title=f"Item {index}",
            entity="Entidad",
            country="Colombia",
            official_url=f"https://example.com/{index}",
            summary="Resumen",
        )
        for index in range(3)
    ]
    deadline = time.monotonic() + 5.0
    await runner._persist_opportunities(
        cast(Any, SimpleNamespace()),
        cast(Any, SimpleNamespace(logs=[])),
        items,
        None,
        deadline=deadline,
    )

    assert seen["deadline"] == deadline


# ── 2. Concurrent detail walk bounded by the domain budget ─────────────────


async def test_detail_walk_uses_domain_slots_concurrently(monkeypatch):
    """RED: same-host detail pages run in parallel up to the domain budget."""
    from app.connectors.common import enrich_candidates_batch

    _budget(monkeypatch, {"example.com": {"max_concurrent": 2, "delay_seconds": 0}})
    calls, state = _counting_fetch(monkeypatch, latency=0.2)
    candidates = [_candidate(index) for index in range(6)]

    started = time.monotonic()
    enriched = await enrich_candidates_batch(candidates, max_fetches=6)
    elapsed = time.monotonic() - started

    assert state["peak"] == 2, f"expected 2 concurrent fetches, saw {state['peak']}"
    # 6 pages at 0.2s with 2 slots ~= 0.6s of I/O; the serial walk needs 1.2s.
    # (Per-page CPU extraction is ~20ms of dateparser and does not parallelize.)
    assert elapsed < 0.95, f"detail walk did not parallelize: {elapsed:.3f}s"
    assert len(calls) == 6
    assert all(item.close_date is not None for item in enriched)


async def test_detail_walk_serial_when_domain_allows_one_slot(monkeypatch):
    """RED: a 1-slot host (fapesp/minciencias) must stay sequential."""
    from app.connectors.common import enrich_candidates_batch

    _budget(monkeypatch, {"example.com": {"max_concurrent": 1, "delay_seconds": 0}})
    _calls, state = _counting_fetch(monkeypatch, latency=0.05)
    candidates = [_candidate(index) for index in range(4)]

    enriched = await enrich_candidates_batch(candidates, max_fetches=4)

    assert state["peak"] == 1, f"1-slot host ran {state['peak']} fetches concurrently"
    assert all(item.close_date is not None for item in enriched)


async def test_detail_walk_keeps_order_and_count(monkeypatch):
    """PRESERVE: concurrency never reorders or drops candidates."""
    from app.connectors.common import enrich_candidates_batch

    _budget(monkeypatch, {"example.com": {"max_concurrent": 3, "delay_seconds": 0}})
    _counting_fetch(monkeypatch, latency=0.01)
    candidates = [_candidate(index, dated=(index % 2 == 0)) for index in range(9)]

    enriched = await enrich_candidates_batch(candidates, max_fetches=9)

    assert [item.official_url for item in enriched] == [item.official_url for item in candidates]
    assert all(item.title for item in enriched)


async def test_pilot_cap_still_limits_fetches(monkeypatch):
    """PRESERVE: pilot sources still fetch at most the per-run window."""
    import app.connectors.common as common

    _budget(monkeypatch, {"example.com": {"max_concurrent": 2, "delay_seconds": 0}})
    calls, _state = _counting_fetch(monkeypatch, latency=0.01)
    candidates = [_candidate(index) for index in range(12)]

    enriched = await common.enrich_pilot_candidates("novo-nordisk-grants", candidates)

    assert len(enriched) == 12
    assert len(calls) == common.DETAIL_ENRICHMENT_MAX_FETCHES_PER_RUN
    assert sum(1 for item in enriched if item.close_date is not None) == len(calls)


# ── 3. Budget-aware cutoff ─────────────────────────────────────────────────


async def test_detail_walk_stops_before_overrunning_the_budget(monkeypatch):
    """RED: with no budget left for one page, the walk returns partial results."""
    import app.connectors.common as common

    _budget(monkeypatch, {"example.com": {"max_concurrent": 2, "delay_seconds": 0}})
    calls, _state = _counting_fetch(monkeypatch, latency=0.01)
    monkeypatch.setattr(common, "_DETAIL_FETCH_START_MARGIN_S", 0.05)
    candidates = [_candidate(index) for index in range(10)]

    started = time.monotonic()
    enriched = await common.enrich_candidates_batch(candidates, max_fetches=10, budget_s=0.06)
    elapsed = time.monotonic() - started

    assert elapsed < 0.5, f"walk overran its budget: {elapsed:.3f}s"
    assert len(enriched) == 10
    assert 0 < len(calls) < 10, f"expected a partial walk, fetched {len(calls)}"


async def test_detail_walk_does_not_start_when_budget_is_exhausted(monkeypatch):
    """RED: an exhausted budget buys no detail fetch at all (cut vs start)."""
    import app.connectors.common as common

    _budget(monkeypatch, {"example.com": {"max_concurrent": 2, "delay_seconds": 0}})
    calls, _state = _counting_fetch(monkeypatch, latency=0.01)
    candidates = [_candidate(index) for index in range(5)]

    enriched = await common.enrich_candidates_batch(candidates, max_fetches=5, budget_s=0.0)

    assert calls == []
    assert [item.official_url for item in enriched] == [item.official_url for item in candidates]
    assert all(item.close_date is None for item in enriched)


# ── 4. Quality: gap-fill only ─────────────────────────────────────────────


async def test_listing_dates_and_funding_survive_the_walk(monkeypatch):
    """RED: a close_date/funding that arrived in the listing is never replaced."""
    from app.connectors.common import enrich_candidates_batch

    _budget(monkeypatch, {"example.com": {"max_concurrent": 2, "delay_seconds": 0}})
    _counting_fetch(monkeypatch, latency=0.01, html=_OTHER_DETAIL_HTML)
    listing_close = datetime(2026, 12, 30)
    candidates = []
    for index in range(4):
        candidate = _candidate(index)
        candidate.close_date = listing_close
        candidate.funding_amount_raw = "USD 500,000"
        candidates.append(candidate)

    enriched = await enrich_candidates_batch(candidates, max_fetches=4)

    for item in enriched:
        assert item.close_date == listing_close
        assert item.funding_amount_raw == "USD 500,000"
        assert item.title, "title never disappears"


async def test_detail_fills_only_what_is_missing(monkeypatch):
    """RED: detail enrichment still fills a missing close_date under concurrency."""
    from app.connectors.common import enrich_candidates_batch

    _budget(monkeypatch, {"example.com": {"max_concurrent": 2, "delay_seconds": 0}})
    _counting_fetch(monkeypatch, latency=0.01)
    candidates = [_candidate(index) for index in range(3)]

    enriched = await enrich_candidates_batch(candidates, max_fetches=3)

    for item in enriched:
        assert item.close_date is not None
        assert (item.close_date.year, item.close_date.month) == (2026, 12)
        assert item.funding_amount_raw is not None


# ── 5. Detail extraction cache (per URL) ───────────────────────────────────


async def test_detail_extraction_cache_skips_the_second_fetch(monkeypatch):
    """RED: a pilot re-selecting the same ficha must not refetch it every run."""
    import app.connectors.common as common

    _budget(monkeypatch, {"example.com": {"max_concurrent": 2, "delay_seconds": 0}})
    calls, _state = _counting_fetch(monkeypatch, latency=0.01)
    common.clear_detail_extraction_cache()

    first = await common.enrich_candidates_batch([_candidate(0)], max_fetches=1)
    second = await common.enrich_candidates_batch([_candidate(0)], max_fetches=1)

    assert len(calls) == 1, f"expected one fetch across two runs, saw {len(calls)}"
    for batch in (first, second):
        assert batch[0].close_date is not None
        assert batch[0].funding_amount_raw is not None


async def test_detail_cache_never_stores_a_failed_fetch(monkeypatch):
    """RED: a timeout must be retried on the next run, not cached as empty."""
    import app.connectors.common as common

    _budget(monkeypatch, {"example.com": {"max_concurrent": 1, "delay_seconds": 0}})
    common.clear_detail_extraction_cache()

    async def _boom(url: str, *args, **kwargs):
        raise RuntimeError("Connection failed")

    monkeypatch.setattr(common, "fetch_httpx_text", _boom)
    first = await common.enrich_candidates_batch([_candidate(0)], max_fetches=1)
    assert first[0].close_date is None

    calls, _state = _counting_fetch(monkeypatch, latency=0.01)
    second = await common.enrich_candidates_batch([_candidate(0)], max_fetches=1)

    assert len(calls) == 1, "a failed extraction must be retried"
    assert second[0].close_date is not None


async def test_detail_cache_expires_with_its_ttl(monkeypatch):
    """RED: the cache is bounded in time — an expired entry is refetched."""
    import app.connectors.common as common

    _budget(monkeypatch, {"example.com": {"max_concurrent": 2, "delay_seconds": 0}})
    calls, _state = _counting_fetch(monkeypatch, latency=0.01)
    common.clear_detail_extraction_cache()
    monkeypatch.setattr(common, "_DETAIL_EXTRACTION_CACHE_TTL_S", 0.0)

    await common.enrich_candidates_batch([_candidate(0)], max_fetches=1)
    await common.enrich_candidates_batch([_candidate(0)], max_fetches=1)

    assert len(calls) == 2, "expired entries must be refetched"
