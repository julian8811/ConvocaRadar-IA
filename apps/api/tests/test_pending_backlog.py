"""Barrido de backlog para fuentes parkeadas (T5b).

Problema medido: `novo-nordisk-grants` quedó con 37 filas en
`pending_opportunities` y `auto_paused=True`. El scheduler no corre fuentes
parkeadas, así que su cola nunca se drenaba aunque los ítems estuvieran
persistidos.

Contrato: `drain_backlog_sources` procesa como máximo N fuentes por ciclo,
empezando por el backlog más viejo, y **no** reactiva la fuente ni gasta un
scrape. Solo drena.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest


@pytest.mark.asyncio
async def test_drain_backlog_processes_oldest_sources(monkeypatch):
    from app.scraper import pending

    db = MagicMock()
    db.scalars.return_value.all.return_value = ["s1", "s2"]
    db.get.side_effect = lambda model, sid: SimpleNamespace(id=sid, key=sid)

    served: list[str] = []

    async def _fake_drain(db_, source, organization_id=None, deadline=None, **kwargs):  # noqa: ANN001, ANN202
        served.append(source.id)
        return (1, 0, 0)

    monkeypatch.setattr(pending, "drain_pending", _fake_drain)

    totals = await pending.drain_backlog_sources(db, limit_sources=5)

    assert totals == {"sources": 2, "created": 2, "updated": 0, "failed": 0}
    assert served == ["s1", "s2"]
    db.commit.assert_called_once()


@pytest.mark.asyncio
async def test_drain_backlog_skips_missing_source(monkeypatch):
    from app.scraper import pending

    db = MagicMock()
    db.scalars.return_value.all.return_value = ["gone"]
    db.get.return_value = None

    async def _fail(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        raise AssertionError("no debe drenar una fuente inexistente")

    monkeypatch.setattr(pending, "drain_pending", _fail)

    totals = await pending.drain_backlog_sources(db)

    assert totals == {"sources": 0, "created": 0, "updated": 0, "failed": 0}
    db.commit.assert_not_called()


@pytest.mark.asyncio
async def test_drain_backlog_nothing_pending_is_noop(monkeypatch):
    from app.scraper import pending

    db = MagicMock()
    db.scalars.return_value.all.return_value = []

    totals = await pending.drain_backlog_sources(db)

    assert totals["sources"] == 0
    db.commit.assert_not_called()
