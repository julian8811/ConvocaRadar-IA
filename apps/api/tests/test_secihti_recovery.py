"""SECIHTI (ex CONAHCYT) recovery: listing selectors + embedded-JSON opt-out."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from app.connectors.base import RawSourceResult
from app.connectors.configurable_html import ConfigurableHtmlConnector

KEY = "conacyt-mexico"
URL = "https://secihti.mx/convocatorias/"

HTML = """<html><head>
<script type="application/ld+json">
{"@context":"https://schema.org","@graph":[
 {"@type":"WebSite","name":"Convocatorias Archivo - SECIHTI","url":"https://secihti.mx/convocatorias/"},
 {"@type":"Organization","name":"SECIHTI","url":"https://secihti.mx/"}
]}
</script></head>
<body><main>
<article class="post type-convocatoria estatus-convocatoria-abierta">
  <a href="https://secihti.mx/convocatoria/ciencias/convocatoria-2027/">Convocatoria 2027 de Ciencia</a>
  <div>Publicación: 03 Nov 2026</div>
  <div>Cierre: 20 Nov 2027</div>
</article>
</main></body></html>"""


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
                    for item in ast.literal_eval(stmt.value):
                        if item["key"] == key:
                            return item
    raise AssertionError(f"seed definition missing for {key}")


def _connector(config: dict) -> ConfigurableHtmlConnector:
    return ConfigurableHtmlConnector(KEY, URL, config, entity_name="SECIHTI", default_country="Mexico")


def _raw() -> RawSourceResult:
    return RawSourceResult(source_key=KEY, url=URL, content=HTML, content_type="text/html")


def test_seed_points_at_secihti_and_disables_embedded_json() -> None:
    definition = _seed_definition(KEY)
    assert definition["base_url"] == URL
    assert "secihti.mx" in definition["allowed_domains"]
    assert definition["connector_config"]["embedded_json"] is False


@pytest.mark.asyncio
async def test_seed_config_parses_only_the_real_call() -> None:
    definition = _seed_definition(KEY)
    candidates = await _connector(definition["connector_config"]).parse(_raw())

    assert len(candidates) == 1
    assert candidates[0].title == "Convocatoria 2027 de Ciencia"
    assert candidates[0].official_url.endswith("/convocatoria-2027/")
    assert candidates[0].close_date is not None
    assert candidates[0].close_date.date().isoformat() == "2027-11-20"


@pytest.mark.asyncio
async def test_embedded_json_stays_on_by_default() -> None:
    """The opt-out is per source: default behaviour must not change."""
    config = dict(_seed_definition(KEY)["connector_config"])
    config.pop("embedded_json")
    candidates = await _connector(config).parse(_raw())

    titles = {c.title for c in candidates}
    assert "Convocatorias Archivo - SECIHTI" in titles
    assert "Convocatoria 2027 de Ciencia" in titles
