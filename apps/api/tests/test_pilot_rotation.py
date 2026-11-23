"""Pilot enrichment must rotate through the missing candidates.

Sources re-emit the same candidates every run. A stable first-N slice enriched
the same five forever; the seed-derived rotation gives every candidate a turn.
"""

from __future__ import annotations

import pytest

from app.connectors.base import OpportunityCandidate
from app.connectors.common import _rotating_slice


def test_rotation_covers_every_item_across_seeds() -> None:
    items = list(range(12))
    covered: set[int] = set()
    for seed in range(12):
        batch = _rotating_slice(items, 5, seed)
        assert len(batch) == 5
        covered.update(batch)
    assert covered == set(items)


def test_rotation_is_deterministic_and_wraps() -> None:
    items = list(range(7))
    assert _rotating_slice(items, 3, 6) == [6, 0, 1]
    assert _rotating_slice(items, 3, 6) == [6, 0, 1]


def test_small_list_returns_everything() -> None:
    assert _rotating_slice([1, 2, 3], 5, 2) == [1, 2, 3]


@pytest.mark.asyncio
async def test_pilot_enrichment_uses_the_rotating_slice(monkeypatch) -> None:
    import app.connectors.common as common

    candidates = [
        OpportunityCandidate(
            title=f"T{i}", entity="E", country="C", official_url=f"https://e/{i}"
        )
        for i in range(12)
    ]
    calls: list[list[str]] = []

    async def _fake_batch(batch, budget_s=None):  # noqa: ANN001, ANN202
        calls.append([c.official_url for c in batch])
        return []

    monkeypatch.setattr(common, "enrich_candidates_batch", _fake_batch)
    monkeypatch.setattr(common, "DETAIL_ENRICHMENT_MAX_FETCHES_PER_RUN", 5)

    await common.enrich_pilot_candidates(
        "secihti-mexico-ciencias", candidates, rotation_seed=0
    )
    await common.enrich_pilot_candidates(
        "secihti-mexico-ciencias", candidates, rotation_seed=5
    )

    assert calls[0] == [f"https://e/{i}" for i in range(5)]
    assert calls[1] == [f"https://e/{i}" for i in range(5, 10)]
