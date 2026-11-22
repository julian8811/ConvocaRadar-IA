"""Recovery of minagricultura-convocatorias (2026-11-22).

The home page has no item container the connector can read; the dedicated
listing at ``/convocatorias`` wraps each call in ``div.frame-type-ce_card``.
These tests pin the re-pointed base URL and the new list selector against a
fixture that mirrors the real markup (header + h2 + link per card).
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from app.connectors.configurable_html import ConfigurableHtmlConnector

KEY = "minagricultura-convocatorias"
LISTING_URL = "https://www.minagricultura.gov.co/convocatorias"

FIXTURE = """<html><body><main>
<div class="frame frame-default frame-type-ce_card frame-layout-0">
  <header><h2>Elección del Representante de las Cooperativas – FNP 2026-2028</h2></header>
  <a href="https://www.minagricultura.gov.co/fileadmin/convocatorias/reglamento.pdf">Descargar</a>
</div>
<div class="frame frame-default frame-type-ce_card frame-layout-0">
  <header><h2>Convocatoria y Reglamento – FONAV 2026-2028</h2></header>
  <a href="https://www.minagricultura.gov.co/fileadmin/Cadenas/fonav.pdf">Descargar</a>
</div>
<div class="frame frame-default frame-type-ce_card frame-layout-0">
  <header><h2>Proyecto Apoyo Alianzas Productivas (PAAP)</h2></header>
  <a href="https://www.minagricultura.gov.co/el-ministerio/direcciones/paap">Ver más</a>
</div>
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


def test_seed_points_at_the_listing_and_the_card_container() -> None:
    definition = _seed_definition(KEY)
    assert definition["base_url"] == LISTING_URL
    assert ".frame-type-ce_card" in definition["connector_config"]["list_selectors"]


@pytest.mark.asyncio
async def test_parse_yields_three_calls_with_official_url() -> None:
    definition = _seed_definition(KEY)
    connector = ConfigurableHtmlConnector(
        KEY,
        definition["base_url"],
        definition["connector_config"],
        entity_name=definition["name"],
        default_country=definition["country"],
    )

    candidates = await connector.parse(
        _raw(FIXTURE, definition["base_url"])
    )

    assert len(candidates) == 3
    assert all(c.official_url for c in candidates)
    titles = {c.title for c in candidates}
    assert any("FONAV 2026-2028" in title for title in titles)
    assert any("PAAP" in title for title in titles)


def _raw(html: str, url: str):
    from app.connectors.base import RawSourceResult

    return RawSourceResult(source_key=KEY, url=url, content=html, content_type="text/html")
