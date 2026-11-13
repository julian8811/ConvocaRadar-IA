"""``items_created`` debe contar filas distintas, no candidatos persistidos.

Medición prod 2026-11 (30 días): ``items_created`` sumó 572 mientras las filas
nuevas reales fueron 97 — sobreconteo 5,9×. Causa: la comparación
``first_seen_at == last_seen_at`` también se cumple cuando un candidato colapsa,
dentro de la misma corrida, sobre una fila creada hace un instante.

Política fijada acá:
- ``created`` = filas nuevas distintas de esta corrida.
- un candidato que colapsa sobre una fila ya vista en la corrida cuenta como
  ``updated`` (es un duplicado intra-run, y sigue apareciendo en cuarentena).
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite:///./test_convocaradar.db")

from app.schemas import OpportunityCreate  # noqa: E402


def _items(n: int) -> list[OpportunityCreate]:
    return [
        OpportunityCreate(
            title=f"Metric item {i}",
            entity="Test Entity",
            country="Colombia",
            official_url=f"https://example.com/metric/{i}",
            summary=f"Summary {i}",
        )
        for i in range(n)
    ]


def _row(row_id: str, *, created_now: bool, url: str | None = None) -> SimpleNamespace:
    now = datetime.now(UTC).replace(tzinfo=None)
    first = now
    last = now if created_now else now.replace(year=now.year - 1)
    return SimpleNamespace(
        id=row_id, first_seen_at=first, last_seen_at=last, official_url=url
    )


def _dup_quarantine_count(run: SimpleNamespace) -> int:
    return sum(
        1
        for entry in run.logs
        if isinstance(entry, dict)
        and entry.get("level") == "quarantine"
        and entry.get("reason") == "duplicado"
    )


@pytest.mark.asyncio
async def test_intra_run_duplicate_is_not_counted_as_created(monkeypatch):
    """RED: 3 candidatos que colapsan en la MISMA fila nueva = 1 alta, no 3."""
    from app.scraper import runner

    same_row = _row("row-1", created_now=True)

    async def _create(db, data, organization_id=None):  # noqa: ANN001, ANN202
        return same_row

    monkeypatch.setattr(runner, "create_opportunity", _create)
    monkeypatch.setattr(runner, "_warm_url_cache", AsyncMock())

    run = SimpleNamespace(logs=[])
    created, updated, failed = await runner._persist_opportunities(
        MagicMock(), run, _items(3), None
    )

    assert failed == 0
    assert created == 1, "una sola fila nueva debe contar como un alta"
    assert updated == 2, "las reapariciones en la corrida son duplicados"
    assert _dup_quarantine_count(run) == 2


@pytest.mark.asyncio
async def test_distinct_new_rows_are_all_counted_as_created(monkeypatch):
    """Paridad: filas nuevas distintas siguen contando una por una."""
    from app.scraper import runner

    async def _create(db, data, organization_id=None):  # noqa: ANN001, ANN202
        return _row(f"id-{data.title}", created_now=True, url=data.official_url)

    monkeypatch.setattr(runner, "create_opportunity", _create)
    monkeypatch.setattr(runner, "_warm_url_cache", AsyncMock())

    run = SimpleNamespace(logs=[])
    created, updated, failed = await runner._persist_opportunities(
        MagicMock(), run, _items(3), None
    )

    assert (created, updated, failed) == (3, 0, 0)


@pytest.mark.asyncio
async def test_existing_row_update_is_not_a_new_created(monkeypatch):
    """Regresión: una fila preexistente que cambia sigue contando como updated."""
    from app.scraper import runner

    async def _create(db, data, organization_id=None):  # noqa: ANN001, ANN202
        return _row(f"id-{data.title}", created_now=False, url=data.official_url)

    monkeypatch.setattr(runner, "create_opportunity", _create)
    monkeypatch.setattr(runner, "_warm_url_cache", AsyncMock())

    run = SimpleNamespace(logs=[])
    created, updated, failed = await runner._persist_opportunities(
        MagicMock(), run, _items(2), None
    )

    assert (created, updated, failed) == (0, 2, 0)
