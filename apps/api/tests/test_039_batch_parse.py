"""039 parse fixtures for 7-source expansion. Mocked fetch only.

NOTE (F1 fuentes-cirugia-mayor): eu-creative-europe-calls migrated to the
unified F&T v2 connector — see tests/test_ft_search_v2.py.

NOTE (cultured): sicon-bogota-estimulos el SICON ya no es el canal oficial —
la portada sólo avisa y la API pública de CultuRed es la fuente (seed:
``source_type: api``, sin ``connector_config``; conector
``cultured.CulturedBogotaConnector``). Su caso vive en
tests/test_cultured_connector.py y la política queda fijada abajo en
``test_sicon_is_api_backed_after_migration``.
"""

from __future__ import annotations

import ast
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app.connectors.configurable_html import ConfigurableHtmlConnector

BATCH = {
    "eu-eacea-grants": {
        "url": "https://www.eacea.ec.europa.eu/grants_en",
        "entity": "EACEA",
        "html": """<html><body><main>
<article><h2><a href="/grants/grant-1">EACEA Erasmus+ Grant 2026</a></h2></article>
<article><h2><a href="/grants/grant-2">Creative Europe Culture Grant</a></h2></article>
</main></body></html>""",
        "titles": ("EACEA Erasmus+ Grant 2026", "Creative Europe Culture Grant"),
    },
    "eu-culture-moves-europe": {
        "url": "https://culture.ec.europa.eu/creative-europe/creative-europe-culture-strand/culture-moves-europe",
        "entity": "Culture Moves Europe",
        "html": """<html><body><main>
<article><h2><a href="/culture-moves/call-1">Individual Mobility Action 2026</a></h2></article>
</main></body></html>""",
        "titles": ("Individual Mobility Action 2026",),
    },
    "ibermedia-convocatorias": {
        "url": "https://www.programaibermedia.com/convocatorias/",
        "entity": "Ibermedia",
        "html": """<html><body><main>
<article><h2><a href="/convocatorias/desarrollo-2026">Ibermedia Desarrollo 2026</a></h2></article>
</main></body></html>""",
        "titles": ("Ibermedia Desarrollo 2026",),
    },
    "ibermusicas-convocatorias": {
        "url": "https://ibermusicas.org/",
        "entity": "Ibermúsicas",
        "html": """<html><body><main>
<article><h2><a href="/convocatoria-2026">Ibermúsicas Ayudas a la Movilidad 2026</a></h2></article>
</main></body></html>""",
        "titles": ("Ibermúsicas Ayudas a la Movilidad 2026",),
    },
    "eurimages-council-europe": {
        "url": "https://www.coe.int/en/web/eurimages",
        "entity": "Eurimages",
        "html": """<html><body><main>
<article><h2><a href="/eurimages/call-1">Eurimages Co-production Support 2026</a></h2></article>
</main></body></html>""",
        "titles": ("Eurimages Co-production Support 2026",),
    },
    "erasmus-plus-opportunities": {
        "url": "https://erasmus-plus.ec.europa.eu/opportunities/opportunities-for-organisations",
        "entity": "Erasmus+",
        "html": """<html><body><main>
<article><h2><a href="/opportunities/ka2-2026">Erasmus+ KA2 Cooperation Partnerships 2026</a></h2></article>
</main></body></html>""",
        "titles": ("Erasmus+ KA2 Cooperation Partnerships 2026",),
    },
}


def _seed_definition(key: str) -> dict:
    seed_path = Path(__file__).resolve().parents[1] / "app" / "db" / "seed.py"
    tree = ast.parse(seed_path.read_text(encoding="utf-8"))
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef) or node.name != "seed_default_sources":
            continue
        for stmt in node.body:
            if not isinstance(stmt, ast.Assign):
                continue
            for target in stmt.targets:
                if isinstance(target, ast.Name) and target.id == "source_definitions":
                    defs = {item["key"]: item for item in ast.literal_eval(stmt.value)}
                    return defs[key]
    raise AssertionError(f"definition missing for {key}")


def _seed_config(key: str) -> dict:
    return _seed_definition(key)["connector_config"]


@pytest.mark.asyncio
@pytest.mark.parametrize("key", list(BATCH))
async def test_039_parse_fixture(key: str, monkeypatch: pytest.MonkeyPatch) -> None:
    meta = BATCH[key]
    mock = AsyncMock(return_value=(meta["url"], meta["html"], "text/html"))
    monkeypatch.setattr("app.connectors.common.fetch_httpx_text", mock)
    connector = ConfigurableHtmlConnector(
        key,
        meta["url"],
        _seed_config(key),
        entity_name=meta["entity"],
        default_country="International",
    )
    raw = await connector.fetch()
    candidates = await connector.parse(raw)
    assert len(candidates) >= 1
    titles = {c.title for c in candidates}
    assert any(
        any(expected.lower() in title.lower() for title in titles) for expected in meta["titles"]
    ), titles


def test_sicon_is_api_backed_after_migration() -> None:
    """SICON se retiró: la clave vive en la API pública de CultuRed.

    El conector HTML de 039 ya no aplica: el seed apunta a
    ``fomento.cultured.gov.co`` con ``source_type: api`` y sin
    ``connector_config``, y la factory resuelve ``CulturedBogotaConnector``
    (cobertura de parse en tests/test_cultured_connector.py).
    """
    from app.connectors.cultured_api import CulturedBogotaConnector
    from app.connectors.factory import connector_for

    definition = _seed_definition("sicon-bogota-estimulos")
    assert definition["source_type"] == "api"
    assert "connector_config" not in definition
    assert "cultured.gov.co" in definition["base_url"]
    connector = connector_for("sicon-bogota-estimulos", definition["base_url"], source_type="api")
    assert isinstance(connector, CulturedBogotaConnector)
