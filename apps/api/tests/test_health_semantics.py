"""Semántica de salud de fuentes (2026-11-13).

Contexto medido: 201/202 fuentes tenían `selector_failures >= 5` y 199
`consecutive_empty_runs >= 5`, y por eso quedaron auto-pausadas. La causa no
eran portales rotos: eran rechazos por política contados como fallas.

Contrato fijado acá:
- **Falla de selector** = página con contenido real (>= 20 KB) y parser que no
  extrajo ningún candidato. Es evidencia estructural.
- Rechazos por política (vigencia, validación) o páginas vacías **no** son
  falla de selector: `candidates_parsed > 0` ya prueba que el parser vive.
- **Tick estático** (fingerprint idéntico) es saludable: resetea los contadores
  en vez de acumularlos.
- `consecutive_empty_runs` mide "no se extrajo nada", no "no se persistió nada".
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.scraper import runner


def _source(**kw):
    base = dict(
        id="s1",
        key="src",
        name="Src",
        country="CO",
        region=None,
        category=[],
        auto_paused=False,
        consecutive_empty_runs=0,
        selector_failures=0,
        last_success_at=None,
        last_error=None,
        last_item_count=0,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _run():
    return SimpleNamespace(
        status="running",
        finished_at=None,
        items_found=0,
        items_created=0,
        items_updated=0,
        items_failed=0,
        logs=[],
    )


def _task():
    return SimpleNamespace(id="t1", status="running", finished_at=None, result=None)


def _finalize(source, stats):
    runner._finalize_run(
        MagicMock(), _run(), _task(), source, [], 0, 0, 0, stats
    )


@pytest.fixture(autouse=True)
def _no_alert(monkeypatch):
    monkeypatch.setattr(runner, "create_source_health_alert", lambda *a, **k: None)


def test_static_tick_is_healthy_and_resets_counters():
    source = _source(consecutive_empty_runs=4, selector_failures=3)
    _finalize(
        source,
        {"dom_unchanged_skipped": True, "candidates_parsed": 0, "raw_content_length": 900},
    )

    assert source.consecutive_empty_runs == 0, "página idéntica no es corrida vacía"
    assert source.selector_failures == 0
    assert source.auto_paused is False


def test_structural_zero_extraction_counts_as_selector_failure():
    source = _source()
    _finalize(
        source,
        {"candidates_parsed": 0, "raw_content_length": 50_000},
    )

    assert source.selector_failures == 1, "página con contenido y 0 extraídos = falla estructural"


def test_empty_page_is_not_a_selector_failure():
    source = _source()
    _finalize(
        source,
        {"candidates_parsed": 0, "raw_content_length": 2_000},
    )

    assert source.selector_failures == 0, "página vacía no prueba que el selector esté roto"


def test_policy_rejections_are_not_selector_failures():
    """El caso que mató la flota: 140 parseados, 0 persistidos por política."""
    source = _source()
    _finalize(
        source,
        {"candidates_parsed": 140, "raw_content_length": 300_000},
    )

    assert source.selector_failures == 0
    assert source.consecutive_empty_runs == 0, "extrajo 140: la fuente no está vacía"
    assert source.auto_paused is False


def test_five_structural_failures_still_pause():
    source = _source(selector_failures=4)
    _finalize(source, {"candidates_parsed": 0, "raw_content_length": 80_000})

    assert source.selector_failures == 5
    assert source.auto_paused is True
