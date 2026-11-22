"""connector_config round-trip: factory → registry → connector, and runner merge.

The per-source config used to be dropped twice: the factory's registry branch
never forwarded it, and the runner replaced it with the connector's persisted
state. These tests pin both seams and the constructor-signature filter that
keeps connectors without ``**kwargs`` constructible.
"""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.db.session import Base
from app.models import Source

FINDETER_XML = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://www.findeter.gov.co/convocatorias/paf-dps-i-001-2026</loc></url>
  <url><loc>https://www.findeter.gov.co/convocatorias/paf-dps-i-002-2026</loc></url>
</urlset>
"""

FINDETER_SEED_CONFIG = {
    "list_selectors": ["a[href*='/convocatorias/']"],
    "date_labels": ["Cierre:"],
}


def test_connector_for_delivers_fetch_engine_override() -> None:
    """The documented per-source engine override must survive connector_for()."""
    from app.connectors.factory import connector_for

    connector = connector_for(
        "afdb-current-solicitations",
        "https://www.afdb.org/x",
        "html",
        connector_config={"fetch_engine": "httpx"},
    )
    assert getattr(connector, "_fetch_engine", None) == "httpx"


@pytest.mark.parametrize("key", ["anii-uruguay", "apc-colombia"])
def test_get_connector_filters_kwargs_constructors_do_not_accept(key: str) -> None:
    """Connectors declaring ``__init__(self, base_url=None)`` must not TypeError."""
    from app.connectors.registry import get_connector

    connector = get_connector(key, "https://example.com/x", connector_config={"a": 1})
    assert connector.base_url == "https://example.com/x"


class TestMergeConnectorConfig:
    def test_state_wins_and_declarative_keys_survive(self) -> None:
        from app.scraper.runner import _merge_connector_config as merge

        current = {"list_selectors": ["a"], "processed_hashes": ["old"]}

        assert merge(current, {"processed_hashes": ["new"]}) == {
            "list_selectors": ["a"],
            "processed_hashes": ["new"],
        }

    def test_inputs_are_not_mutated(self) -> None:
        from app.scraper.runner import _merge_connector_config as merge

        current = {"list_selectors": ["a"], "processed_hashes": ["old"]}
        snapshot = dict(current)
        merge(current, {"processed_hashes": ["new"]})
        assert current == snapshot

    @pytest.mark.parametrize(
        ("current", "updated", "expected"),
        [
            ({"a": 1}, None, {"a": 1}),
            (None, {"a": 1}, {"a": 1}),
            (None, None, None),
        ],
    )
    def test_edge_cases(self, current, updated, expected) -> None:
        from app.scraper.runner import _merge_connector_config as merge

        assert merge(current, updated) == expected


@pytest.fixture()
def db() -> Iterator[Session]:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    session = factory()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.mark.asyncio
async def test_runner_persists_state_without_dropping_declarative_keys(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The seam that mattered: persisting state must not wipe the seed config."""
    from app.connectors.base import RawSourceResult, ValidationResult
    from app.scraper import runner as runner_module

    async def _fetch():
        return RawSourceResult(
            source_key="findeter-convocatorias", url="https://e/x", content="<html></html>"
        )

    async def _parse(_raw):
        return []

    async def _validate(_candidate):
        return ValidationResult(ok=True)

    state = {"processed_hashes": ["h1"], "cursor": "sitemap.xml"}
    connector = SimpleNamespace(
        fetch=_fetch,
        parse=_parse,
        validate=_validate,
        get_updated_config=lambda: dict(state),
    )
    monkeypatch.setattr("app.connectors.factory.connector_for", lambda *a, **k: connector)
    monkeypatch.setattr("app.services.validation.async_url_is_reachable", lambda _url: _true())

    source = Source(
        name="findeter-convocatorias",
        key="findeter-convocatorias",
        base_url="https://www.findeter.gov.co/convocatorias",
    )
    source.connector_config = dict(FINDETER_SEED_CONFIG)
    db.add(source)
    db.commit()

    await runner_module._scrape_candidates(source, {})

    stored = source.connector_config
    assert isinstance(stored, dict)
    assert stored["processed_hashes"] == ["h1"]
    assert stored["cursor"] == "sitemap.xml"
    for key, value in FINDETER_SEED_CONFIG.items():
        assert stored[key] == value, f"declarative key {key} lost"


async def _true() -> bool:
    return True
