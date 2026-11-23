"""Backlog drain: skip the LLM but keep the local date extraction."""

from __future__ import annotations

import os
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

os.environ.setdefault("DATABASE_URL", "sqlite:///./test_convocaradar.db")

import pytest  # noqa: E402

from app.schemas import OpportunityCreate  # noqa: E402


@pytest.mark.asyncio
async def test_create_opportunity_enrich_false_skips_llm_and_keeps_dates(monkeypatch):
    from app.services import opportunity as svc

    calls: list[int] = []

    async def _enrich(data):  # noqa: ANN001, ANN202
        calls.append(1)
        raise AssertionError("enrichment must not run during backlog drain")

    monkeypatch.setattr(svc, "enrich_opportunity_payload", _enrich)
    monkeypatch.setattr(svc, "is_noise_payload", lambda *a, **k: False)
    monkeypatch.setattr(svc, "url_check_is_untrusted", lambda key: True)
    monkeypatch.setattr(svc, "find_duplicate_opportunity", lambda *a, **k: None)

    db = MagicMock()
    db.scalar.return_value = None
    data = OpportunityCreate(
        title="Convocatoria X 2027",
        entity="Entidad",
        country="Colombia",
        official_url="https://example.com/x",
        summary="Resumen",
        raw_text="Cierre: 30 de junio de 2027",
    )

    result = await svc.create_opportunity(db, data, None, enrich=False)

    assert calls == []
    assert db.add.called
    assert result.close_date is not None
    assert result.close_date.date() == datetime(2027, 6, 30).date()


def _opportunity_row() -> SimpleNamespace:
    from types import SimpleNamespace

    return SimpleNamespace(
        title="T",
        entity="E",
        country="C",
        region=None,
        language="es",
        summary="s",
        description="",
        raw_text="r",
        official_url="https://e/x",
        application_url=None,
        open_date=None,
        close_date=None,
        funding_amount_value=None,
        funding_amount_raw=None,
        funding_amount_currency=None,
        categories=["a"],
        topics=["t"],
        requirements=[],
        documents_required=[],
        evaluation_criteria=[],
        restrictions=[],
        eligible_applicants=[],
        risk_flags=[],
        confidence_score=0.5,
        status="open",
        organization_id=None,
    )


@pytest.mark.asyncio
async def test_unchanged_update_skips_embedding_and_scoring(monkeypatch):
    from unittest.mock import AsyncMock, MagicMock

    from app.services import opportunity as svc

    op = _opportunity_row()
    monkeypatch.setattr(svc, "_update_opportunity", lambda *a, **k: None)
    embed = AsyncMock()
    monkeypatch.setattr(svc, "upsert_opportunity_embedding", embed)
    data = OpportunityCreate(
        title="T", entity="E", country="C", official_url="https://e/x", summary="s"
    )

    await svc._update_and_score(MagicMock(), op, data, "T", None)

    embed.assert_not_awaited()


@pytest.mark.asyncio
async def test_changed_update_still_embeds(monkeypatch):
    from unittest.mock import AsyncMock, MagicMock

    from app.services import opportunity as svc

    op = _opportunity_row()

    def _change(row, data, title, db=None):  # noqa: ANN001, ANN202
        row.summary = "resumen nuevo"

    monkeypatch.setattr(svc, "_update_opportunity", _change)
    embed = AsyncMock()
    monkeypatch.setattr(svc, "upsert_opportunity_embedding", embed)
    data = OpportunityCreate(
        title="T", entity="E", country="C", official_url="https://e/x", summary="resumen nuevo"
    )

    await svc._update_and_score(MagicMock(), op, data, "T", None)

    embed.assert_awaited_once()
