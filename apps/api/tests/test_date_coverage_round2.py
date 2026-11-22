"""Cobertura de `close_date` — segunda ronda de la auditoría de fechas.

Origen: `odd/tasks/fuentes-directorio-mundial.md` S2 (integración con scraper
dedicado) y `odd/tasks/estado-y-plan.md` §3 (reglas de medición). La primera
ronda arregló 5 fuentes clase A con `extract_close_date_from_labels`.

Esta ronda audita 16 fuentes y encuentra **tres clase A** — la fecha está en el
listado y el parser no la tomaba — con estructuras distintas:

* `simons-funding`: la tarjeta declara el cierre en un campo propio,
  `<p class="grant-tease__deadline">Apply by December 1, 2026</p>`; la frase
  `Apply by` no estaba entre los `date_labels` de la config, así que el walk a
  la tarjeta no la veía. Medido: 9 de 11 tarjetas con cierre futuro.
* `mincultura-sinac-dashboard`: la tarjeta declara
  `<span>Fecha de cierre: </span><span>16 junio del 2026 11:59 p. m.</span>`;
  el token de fecha compartido (`_DATE_VALUE_ALT`) no aceptaba el artículo
  contracto `del`, así que no había token que parsear. Medido: 10 de 10
  tarjetas con cierre, **todas vencidas** → la ganancia en base hoy es 0.
* `anii-uruguay`: el listado declara la ventana en un campo propio de la
  tarjeta, `<ul><li>27.10.2026 - 16.12.2026</li></ul>`, y la ficha etiqueta los
  mismos dos valores `APERTURA` / `CIERRE`: el final del rango es el cierre.
  Medido: 9 tarjetas abiertas con cierre futuro.

Reglas que fijan estos tests:

(a) la fecha sale de una estructura declarada por la fuente (campo de tarjeta,
    etiqueta o rango con semántica verificada contra la ficha), nunca de prosa
    suelta ni de la tarjeta hermana;
(b) sin fecha declarada → `None` y la marca `close-date-unknown` donde el
    conector la emite (nunca se inventa una fecha);
(c) los formatos que el helper compartido ya leía siguen leyéndose igual
    (`de … de`, rango `del … al …`).

Los fixtures son recortes del markup real; la cabecera de cada uno cita la URL
y el día de captura.
"""

from __future__ import annotations

import ast
import re
from datetime import datetime
from pathlib import Path

import pytest

from app.connectors import common as connectors_common
from app.connectors.base import RawSourceResult
from app.connectors.configurable_html import ConfigurableHtmlConnector
from app.connectors.factory import connector_for

FIXTURES = Path(__file__).parent / "fixtures"
SIMONS_URL = "https://www.simonsfoundation.org/funding-opportunities/"
MINCULTURA_URL = "https://sistemaconvocatorias.mincultura.gov.co/dashboard"
ANII_URL = "https://anii.org.uy/apoyos/investigacion/"

CLOSE_UNKNOWN = "close-date-unknown"


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def _seed_source(key: str) -> dict:
    """Read the real source definition from seed.py (read-only AST)."""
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
    raise AssertionError(f"source definition missing for {key}")


def _connector(key: str):
    source = _seed_source(key)
    return connector_for(
        key,
        source["base_url"],
        source.get("source_type"),
        entity_name=source.get("name"),
        default_country=source.get("country"),
        default_categories=source.get("category"),
        connector_config=source.get("connector_config"),
    )


async def _parse(connector, url: str, fixture: str):
    raw = RawSourceResult(source_key="test", url=url, content=_fixture(fixture))
    return await connector.parse(raw)


def _seed_sources_with_config() -> dict[str, dict]:
    """Every seed source that ships a declarative ``connector_config``."""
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
                    items = ast.literal_eval(stmt.value)
                    return {item["key"]: item for item in items if item.get("connector_config")}
    raise AssertionError("source_definitions missing from seed.py")


def _by_url(candidates, fragment: str):
    matches = [c for c in candidates if fragment in c.official_url]
    assert matches, f"no candidate for {fragment!r}: {[c.official_url for c in candidates]}"
    return matches[0]


# ── simons-funding: campo `Apply by` de la tarjeta ──────────────────────────


async def test_simons_apply_by_field_becomes_close_date():
    candidates = await _parse(
        _connector("simons-funding"), SIMONS_URL, "simons_funding_opportunities_round2.html"
    )

    card = _by_url(candidates, "targeted-grants-to-mathai-institutes-2027")
    assert card.close_date == datetime(2026, 12, 1)

    other = _by_url(candidates, "conference-support-for-rare-neurodevelopmental-disorder")
    assert other.close_date == datetime(2027, 3, 11)


async def test_simons_card_without_deadline_field_stays_undated():
    candidates = await _parse(
        _connector("simons-funding"), SIMONS_URL, "simons_funding_opportunities_round2.html"
    )

    card = _by_url(candidates, "new-ideas-request-for-applications/")
    assert card.close_date is None
    assert CLOSE_UNKNOWN in card.topics


async def test_simons_nav_link_does_not_borrow_a_card_deadline():
    candidates = await _parse(
        _connector("simons-funding"), SIMONS_URL, "simons_funding_opportunities_round2.html"
    )

    # The nav anchor matches the first list_selector (`a[href*='funding']`) and
    # shares the page with dated cards: it must stay undated.
    nav = [c for c in candidates if c.official_url.rstrip("/") == SIMONS_URL.rstrip("/")]
    assert nav, "navigation anchor missing from candidates"
    assert all(c.close_date is None for c in nav)


def test_simons_seed_selectors_survive_the_label_merge():
    connector = _connector("simons-funding")
    seed_config = _seed_source("simons-funding")["connector_config"]

    assert isinstance(connector, ConfigurableHtmlConnector)
    assert connector.config.list_selectors == seed_config["list_selectors"]
    assert "Apply by" in connector.config.date_labels
    # Declared labels of the source are preserved, not replaced.
    for label in seed_config["date_labels"]:
        assert label in connector.config.date_labels


def test_extra_labels_do_not_leak_into_other_configurable_sources():
    changed = []
    for key, source in _seed_sources_with_config().items():
        connector = connector_for(
            key,
            source["base_url"],
            source.get("source_type"),
            entity_name=source.get("name"),
            default_country=source.get("country"),
            default_categories=source.get("category"),
            connector_config=source["connector_config"],
        )
        if not isinstance(connector, ConfigurableHtmlConnector):
            continue
        if connector.config.date_labels != source["connector_config"]["date_labels"]:
            changed.append(key)

    assert changed == ["simons-funding"]


# ── mincultura: etiqueta `Fecha de cierre` con `del` ────────────────────────


async def test_mincultura_labelled_cierre_parses_with_del():
    candidates = await _parse(
        _connector("mincultura-sinac-dashboard"),
        MINCULTURA_URL,
        "mincultura_sinac_dashboard_round2.html",
    )

    first = _by_url(candidates, "verConvocatoria/1301")
    assert first.close_date == datetime(2026, 6, 16)

    second = _by_url(candidates, "verConvocatoria/1300")
    assert second.close_date == datetime(2026, 4, 27)


# ── anii-uruguay: rango del campo de calendario de la tarjeta ───────────────


async def test_anii_range_end_is_the_close_date():
    candidates = await _parse(
        _connector("anii-uruguay"), ANII_URL, "anii_uruguay_listing_round2.html"
    )

    fondo = _by_url(candidates, "/701/fondo-vaz-ferreira")
    assert fondo.close_date == datetime(2026, 12, 16)

    sni = _by_url(candidates, "/258/sistema-nacional-de-investigadores-2026")
    assert sni.close_date == datetime(2026, 12, 17)


async def test_anii_card_without_schedule_field_stays_undated():
    candidates = await _parse(
        _connector("anii-uruguay"), ANII_URL, "anii_uruguay_listing_round2.html"
    )

    permanent = _by_url(candidates, "/254/credito-fiscal-a-empresas")
    assert permanent.close_date is None


async def test_anii_table_row_cell_supplies_the_close_date():
    candidates = await _parse(
        _connector("anii-uruguay"), ANII_URL, "anii_uruguay_listing_round2.html"
    )

    # Same listing served as a table: title and window sit in separate cells and
    # the surviving candidate is the one anchored on the date cell.
    row_card = _by_url(candidates, "/702/lineas-de-investigacion-en-inteligencia-artificial")
    assert row_card.close_date == datetime(2026, 11, 25)

    other_row = _by_url(candidates, "/694/uso-estrategico-de-datos")
    assert other_row.close_date == datetime(2026, 12, 8)


async def test_anii_closed_call_keeps_its_declared_past_date():
    candidates = await _parse(
        _connector("anii-uruguay"), ANII_URL, "anii_uruguay_listing_round2.html"
    )

    # The closed block does declare a window; the connector reports it as it is
    # and the vigencia policy (not the connector) decides to drop it.
    closed = _by_url(candidates, "/655/sprintuy-2026")
    assert closed.close_date == datetime(2026, 7, 21)


async def test_anii_card_title_excludes_the_schedule_range():
    """The card anchor wraps title + dates; the title must not swallow them."""
    candidates = await _parse(
        _connector("anii-uruguay"), ANII_URL, "anii_uruguay_listing_round2.html"
    )

    assert _by_url(candidates, "/701/fondo-vaz-ferreira").title == "FONDO VAZ FERREIRA"
    assert (
        _by_url(candidates, "/258/sistema-nacional-de-investigadores-2026").title
        == "SISTEMA NACIONAL DE INVESTIGADORES 2026"
    )


async def test_anii_table_row_uses_the_title_cell_not_the_date_cell():
    """The row anchors both cells; only the title cell is a call."""
    candidates = await _parse(
        _connector("anii-uruguay"), ANII_URL, "anii_uruguay_listing_round2.html"
    )

    row = _by_url(candidates, "/702/lineas-de-investigacion-en-inteligencia-artificial")
    assert "LÍNEAS DE INVESTIGACIÓN" in row.title
    assert not re.match(r"^\d{1,2}\.\d{1,2}\.\d{4}", row.title)


async def test_anii_no_candidate_title_is_a_bare_window():
    candidates = await _parse(
        _connector("anii-uruguay"), ANII_URL, "anii_uruguay_listing_round2.html"
    )

    window = re.compile(r"^\s*\d{1,2}\.\d{1,2}\.\d{4}\s*[-–]\s*\d{1,2}\.\d{1,2}\.\d{4}\s*$")
    assert candidates
    assert all(not window.match(c.title) for c in candidates)


# ── helper compartido: lo que ya leía, se sigue leyendo igual ───────────────


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Cierre: 30 de junio de 2027", datetime(2027, 6, 30)),
        ("Deadline: December 1, 2026", datetime(2026, 12, 1)),
        ("Fecha límite: 15/03/2027", datetime(2027, 3, 15)),
        # Range end wins, with and without the contracted article.
        ("Cierre: 30 de junio al 15 de julio del 2027", datetime(2027, 7, 15)),
        ("Fecha de cierre: 26 mayo del 2027 12:00 a. m.", datetime(2027, 5, 26)),
    ],
)
def test_label_extraction_keeps_previous_formats(text, expected):
    labels = ["Cierre:", "Fecha de cierre:", "Fecha límite:", "Deadline:"]
    assert connectors_common.extract_close_date_from_labels(text, labels) == expected
