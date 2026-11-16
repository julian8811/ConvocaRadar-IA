"""El batch de enriquecimiento no puede escaparse del presupuesto por fuente.

Contexto medido en producción (2026-11-16): con `EXTRACTION_BATCH_ENABLED=true`
una corrida de UNGM pasó de 85,1s a **550,0s** contra un presupuesto de 90s, y
la fuente siguiente terminó en `PendingRollbackError`. La causa es que
`_batch_enrich` se invocaba fuera de `_scrape_source_candidates_with_timeout`,
así que prender el flag desactivaba la garantía de `scraping_max_source_seconds`.

`_batch_enrich_bounded` cierra ese agujero: el enriquecimiento nunca puede pasar
del presupuesto, y si se pasa se degrada a la lista sin enriquecer en vez de
perder la corrida.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, cast

from app.connectors.base import OpportunityCandidate
from app.scraper import runner

# El guard sólo mueve listas: no necesita candidatos reales para probarse.
Items = cast(Any, list)


async def test_slow_batch_degrades_within_budget(monkeypatch) -> None:
    async def _slow(items):
        await asyncio.sleep(30)
        return ["enriquecido"]

    monkeypatch.setattr(runner, "_batch_enrich", _slow)

    original = cast(Any, ["original"])
    started = time.monotonic()
    out = await runner._batch_enrich_bounded(original, 0.3)
    elapsed = time.monotonic() - started

    assert out == original, "un batch lento no puede perder la corrida"
    assert elapsed < 5, f"el guard no acotó la llamada: {elapsed:.1f}s"


async def test_fast_batch_returns_enriched(monkeypatch) -> None:
    async def _fast(items):
        return [*items, "enriquecido"]

    monkeypatch.setattr(runner, "_batch_enrich", _fast)

    assert await runner._batch_enrich_bounded(cast(Any, ["original"]), 30) == ["original", "enriquecido"]


async def test_batch_error_falls_back_to_input(monkeypatch) -> None:
    async def _boom(items):
        raise RuntimeError("provider caido")

    monkeypatch.setattr(runner, "_batch_enrich", _boom)

    assert await runner._batch_enrich_bounded(cast(Any, ["original"]), 30) == ["original"]
