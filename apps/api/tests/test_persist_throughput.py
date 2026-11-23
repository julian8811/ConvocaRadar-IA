"""Backlog drain: skip the LLM but keep the local date extraction."""

from __future__ import annotations

import os
from datetime import datetime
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
