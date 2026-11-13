"""Totales de cuarentena sin tope (A2, 2026-11-13).

El listado de cuarentena está acotado a `QUARANTINE_CAP_PER_RUN` entradas por
corrida para no inflar la fila del run. Pero de esa lista se derivaban los
totales: en prod mostró 99 `sin_fecha` cuando hubo 137 (-27%).

Contrato: la lista sigue acotada (observabilidad de muestra), y además se
emite una entrada `quarantine totals` con el agregado real por motivo.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.schemas import OpportunityCreate


def _items(n: int) -> list[OpportunityCreate]:
    return [
        OpportunityCreate(
            source_id="src-1",
            title=f"Dup item {i}",
            entity="Test Entity",
            country="Colombia",
            official_url=f"https://example.com/dup/{i}",
            summary=f"Summary {i}",
        )
        for i in range(n)
    ]


def _same_existing_row():
    now = datetime.now(UTC).replace(tzinfo=None)
    return SimpleNamespace(
        id="row-1",
        first_seen_at=now.replace(year=now.year - 1),
        last_seen_at=now,
        official_url="https://example.com/dup/0",
    )


def _totals(run: SimpleNamespace, phase: str) -> dict[str, int] | None:
    for entry in run.logs:
        if (
            isinstance(entry, dict)
            and entry.get("message") == "quarantine totals"
            and entry.get("phase") == phase
        ):
            return entry["counts"]
    return None


@pytest.mark.asyncio
async def test_persist_totals_exceed_the_list_cap(monkeypatch):
    """150 duplicados: la lista se acota, el agregado no."""
    from app.scraper import runner

    async def _dup(db, data, organization_id=None):  # noqa: ANN001, ANN202
        return _same_existing_row()

    monkeypatch.setattr(runner, "create_opportunity", _dup)
    monkeypatch.setattr(runner, "_warm_url_cache", AsyncMock())
    monkeypatch.setattr(runner, "QUARANTINE_CAP_PER_RUN", 10)
    # Aislar A2 del cap de persistencia (50): acá se prueban los totales.
    monkeypatch.setattr(runner, "PERSIST_MAX_ITEMS_PER_RUN", 150)

    run = SimpleNamespace(logs=[])
    created, updated, failed = await runner._persist_opportunities(
        MagicMock(), run, _items(150), None
    )

    assert (created, updated, failed) == (0, 150, 0)

    listed = sum(
        1
        for e in run.logs
        if isinstance(e, dict) and e.get("level") == "quarantine"
    )
    assert listed <= 10, "la lista debe seguir acotada"

    counts = _totals(run, "persist")
    assert counts is not None, "debe emitirse el agregado real"
    assert counts["duplicado"] == 150, "el agregado no se acota"


@pytest.mark.asyncio
async def test_no_totals_entry_when_nothing_quarantined(monkeypatch):
    from app.scraper import runner

    async def _new(db, data, organization_id=None):  # noqa: ANN001, ANN202
        now = datetime.now(UTC).replace(tzinfo=None)
        return SimpleNamespace(
            id=f"id-{data.title}", first_seen_at=now, last_seen_at=now, official_url=data.official_url
        )

    monkeypatch.setattr(runner, "create_opportunity", _new)
    monkeypatch.setattr(runner, "_warm_url_cache", AsyncMock())

    run = SimpleNamespace(logs=[])
    await runner._persist_opportunities(MagicMock(), run, _items(3), None)

    assert _totals(run, "persist") is None
