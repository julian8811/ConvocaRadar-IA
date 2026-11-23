"""Cola durable de excedentes de persistencia (T5).

Medición prod 2026-11: 10.143 candidatos en 30 días descartados por
``PERSIST_MAX_ITEMS_PER_RUN`` en 56 fuentes. El cap se aplica ANTES del dedup,
así que esos ítems se perdían sin saber si eran nuevos.

Contrato fijado acá:
- el excedente por cap y por timebox se ENCOLA (nunca se descarta),
- ``run.logs`` sigue mostrando ``persist capped`` con ``items_skipped`` y ahora
  también ``items_queued`` (mismo número, semántica distinta: no persistido
  ahora, sí recuperable después),
- el drenaje es FIFO, marca ``done`` lo persistido y aparca ``failed`` tras
  ``PENDING_MAX_ATTEMPTS`` intentos.
"""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.models import PendingOpportunity
from app.schemas import OpportunityCreate


def _items(n: int) -> list[OpportunityCreate]:
    return [
        OpportunityCreate(
            source_id="src-1",
            title=f"Queued item {i}",
            entity="Test Entity",
            country="Colombia",
            official_url=f"https://example.com/queued/{i}",
            summary=f"Summary {i}",
        )
        for i in range(n)
    ]


def _result(data: OpportunityCreate, *, new: bool = True) -> SimpleNamespace:
    now = datetime.now(UTC).replace(tzinfo=None)
    return SimpleNamespace(
        id=f"row-{data.title}",
        first_seen_at=now,
        last_seen_at=now if new else now.replace(year=now.year - 1),
        official_url=data.official_url,
    )


def _cap_log(run: SimpleNamespace) -> dict | None:
    for entry in run.logs:
        if isinstance(entry, dict) and entry.get("message") == "persist capped":
            return entry
    return None


def _queued_rows(db: MagicMock) -> list:
    return [call.args[0] for call in db.add.call_args_list if isinstance(call.args[0], PendingOpportunity)]


@pytest.mark.asyncio
async def test_cap_overflow_is_enqueued_not_dropped(monkeypatch):
    """RED: 8 ítems con cap 3 ⇒ 3 persistidos y 5 ENCOLADOS."""
    from app.scraper import runner

    async def _fast(db, data, organization_id=None):  # noqa: ANN001, ANN202
        return _result(data)

    monkeypatch.setattr(runner, "create_opportunity", _fast)
    monkeypatch.setattr(runner, "_warm_url_cache", AsyncMock())
    monkeypatch.setattr(runner, "PERSIST_MAX_ITEMS_PER_RUN", 3)

    db = MagicMock()
    run = SimpleNamespace(logs=[])
    created, updated, _failed = await runner._persist_opportunities(db, run, _items(8), None)

    assert created + updated == 3
    entry = _cap_log(run)
    assert entry is not None
    assert entry["reason"] == "count_cap"
    assert entry["items_skipped"] == 5
    assert entry["items_queued"] == 5, "el excedente debe encolarse, no perderse"

    rows = _queued_rows(db)
    assert len(rows) == 5
    assert all(r.status == "pending" and r.reason == "count_cap" for r in rows)
    # payload serializado y reconstruible
    assert OpportunityCreate(**rows[0].payload).title == "Queued item 3"


@pytest.mark.asyncio
async def test_time_budget_overflow_is_enqueued(monkeypatch):
    """El excedente por timebox también se encola."""
    from app.scraper import runner

    async def _slow(db, data, organization_id=None):  # noqa: ANN001, ANN202
        await asyncio.sleep(0.05)
        return _result(data)

    monkeypatch.setattr(runner, "create_opportunity", _slow)
    monkeypatch.setattr(runner, "_warm_url_cache", AsyncMock())

    db = MagicMock()
    run = SimpleNamespace(logs=[])
    created, updated, _failed = await runner._persist_opportunities(
        db, run, _items(20), None, deadline=time.monotonic() + 0.15
    )

    processed = created + updated
    entry = _cap_log(run)
    assert entry is not None
    assert entry["reason"] == "time_budget"
    assert entry["items_skipped"] == 20 - processed
    assert entry["items_queued"] == 20 - processed
    assert len(_queued_rows(db)) == 20 - processed


@pytest.mark.asyncio
async def test_drain_persists_fifo_and_marks_done(monkeypatch):
    """Drenaje: persiste, marca done y no deja pendientes."""
    from app.services import opportunity as opportunity_service
    from app.scraper.pending import drain_pending

    payload = _items(1)[0].model_dump(mode="json")
    rows = [
        SimpleNamespace(
            id=f"p-{i}", source_id="src-1", organization_id=None, payload=payload,
            status="pending", attempts=0, last_error=None,
        )
        for i in range(2)
    ]

    db = MagicMock()
    db.scalars.return_value.all.return_value = rows

    async def _create(db_, data, organization_id=None, **kwargs):  # noqa: ANN001, ANN202
        return _result(data, new=True)

    monkeypatch.setattr(opportunity_service, "create_opportunity", _create)

    created, updated, failed = await drain_pending(
        db, source=SimpleNamespace(id="src-1", key="src"), organization_id=None
    )

    assert (created, updated, failed) == (2, 0, 0)
    assert all(row.status == "done" for row in rows)


@pytest.mark.asyncio
async def test_drain_parks_failed_after_max_attempts(monkeypatch):
    """Un ítem que siempre falla se aparca tras PENDING_MAX_ATTEMPTS."""
    from app.services import opportunity as opportunity_service
    from app.scraper import pending

    payload = _items(1)[0].model_dump(mode="json")
    row = SimpleNamespace(
        id="p-1", source_id="src-1", organization_id=None, payload=payload,
        status="pending", attempts=0, last_error=None,
    )
    db = MagicMock()
    db.scalars.return_value.all.return_value = [row]

    async def _boom(db_, data, organization_id=None, **kwargs):  # noqa: ANN001, ANN202
        raise ValueError("url muerta")

    monkeypatch.setattr(opportunity_service, "create_opportunity", _boom)

    for _ in range(pending.PENDING_MAX_ATTEMPTS):
        await pending.drain_pending(
            db, source=SimpleNamespace(id="src-1", key="src"), organization_id=None
        )

    assert row.status == "failed"
    assert row.attempts == pending.PENDING_MAX_ATTEMPTS
    assert "url muerta" in row.last_error


@pytest.mark.asyncio
async def test_drain_skips_llm_enrichment(monkeypatch):
    """El drenaje prioriza throughput: no paga una llamada LLM por ítem."""
    from app.services import opportunity as opportunity_service
    from app.scraper.pending import drain_pending

    payload = _items(1)[0].model_dump(mode="json")
    row = SimpleNamespace(
        id="p-1", source_id="src-1", organization_id=None, payload=payload,
        status="pending", attempts=0, last_error=None,
    )
    db = MagicMock()
    db.scalars.return_value.all.return_value = [row]
    captured: dict = {}

    async def _create(db_, data, organization_id=None, **kwargs):  # noqa: ANN001, ANN202
        captured.update(kwargs)
        return _result(data, new=True)

    monkeypatch.setattr(opportunity_service, "create_opportunity", _create)

    await drain_pending(db, source=SimpleNamespace(id="src-1", key="src"), organization_id=None)

    assert captured.get("enrich") is False
