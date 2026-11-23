"""SDDE Bogotá: the closing date lives on the row, not on the title cell."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from app.connectors.base import RawSourceResult
from app.connectors.configurable_html import ConfigurableHtmlConnector

FIXTURE = Path(__file__).parent / "fixtures" / "sdde_bogota_convocatorias.html"
URL = "https://desarrolloeconomico.gov.co/convocatorias/"


def _seed_config() -> dict:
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
                        if item["key"] == "sdde-bogota-convocatorias":
                            return item["connector_config"]
    raise AssertionError("sdde config missing")


@pytest.mark.asyncio
async def test_row_level_extraction_gets_the_year_dated_close() -> None:
    config = _seed_config()
    assert config["list_selectors"][0] == "table tbody tr"
    assert "Fecha de postulación hasta el" in config["date_labels"]

    connector = ConfigurableHtmlConnector(
        "sdde-bogota-convocatorias", URL, config, entity_name="SDDE", default_country="Colombia"
    )
    raw = RawSourceResult(
        source_key="sdde-bogota-convocatorias",
        url=URL,
        content=FIXTURE.read_text(encoding="utf-8"),
        content_type="text/html",
    )

    candidates = await connector.parse(raw)
    by_url = {c.official_url: c for c in candidates}

    dated = by_url["https://desarrolloeconomico.gov.co/documento/26368"]
    assert dated.close_date is not None
    assert dated.close_date.date().isoformat() == "2027-01-19"

    no_year = by_url["https://desarrolloeconomico.gov.co/documento/26619"]
    assert no_year.close_date is None  # "hasta el 20 de diciembre" (sin año)
