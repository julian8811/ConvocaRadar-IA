"""Cobertura de `close_date`: recuperar la fecha autoritativa del listado.

Origen: auditoría de fechas (odd/tasks/fuentes-directorio-mundial.md, S2/L4/L6).
27 fuentes medidas, 4 con la fecha de cierre **dentro del markup del listado**
(clase A) que el parser no extraía: `lundbeck-foundation`, `faperj-brasil`,
`secihti-mexico-*` e `inct-brasil`.

Reglas que estos tests fijan:

(a) la fecha de cierre se toma de la *etiqueta* (`Deadline`, `Cierre:`,
    `Submissão de propostas`, `Inscrições:`) y de su ventana de fechas, con el
    final del rango como fecha autoritativa (una fecha retificada se escribe
    después de la tachada);
(b) nunca se inventa una fecha: sin etiqueta con fecha parseable → `None` y la
    marca `close-date-unknown`;
(c) la fecha ya extraída sobrevive a `thin_fill_candidates` (no la pisa un
    barrido genérico posterior).

Los fixtures son recortes del markup real (ver la cabecera de cada uno).
"""

from __future__ import annotations

import ast
from datetime import date, datetime
from pathlib import Path

import pytest

from app.connectors import common as connectors_common
from app.connectors.base import OpportunityCandidate, RawSourceResult
from app.connectors.configurable_html import ConfigurableHtmlConnector, HtmlConnectorConfig
from app.connectors.generic_html import GenericHtmlConnector
from app.connectors.heading_list_html import HeadingListHtmlConnector

FIXTURES = Path(__file__).parent / "fixtures"
LUNDBECK_URL = "https://lundbeckfonden.com/en/grants-prizes/apply-grants"
FAPERJ_URL = "https://www.faperj.br/?id=28.5.7"
SECIHTI_URL = "https://secihti.mx/convocatoria_categoria/becas-al-extranjero/"
INCT_URL = "https://www.gov.br/cnpq/pt-br/chamadas/abertas-para-submissao"

CLOSE_UNKNOWN = "close-date-unknown"


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def _seed_config(key: str) -> dict:
    """Read the real `Source.connector_config` from seed.py (read-only AST)."""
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
                            return item["connector_config"]
    raise AssertionError(f"connector_config missing for {key}")


def _raw(source_key: str, url: str, name: str) -> RawSourceResult:
    return RawSourceResult(source_key=source_key, url=url, content=_fixture(name))


def _lundbeck() -> HeadingListHtmlConnector:
    return HeadingListHtmlConnector(
        "lundbeck-foundation",
        LUNDBECK_URL,
        entity_name="Lundbeck Foundation",
        default_country="Denmark",
        allowed_domains=["lundbeckfonden.com"],
    )


def _configurable(key: str, url: str) -> ConfigurableHtmlConnector:
    # detail_enrichment off: the audit only needs the list card, and the test
    # must never touch the network.
    config = HtmlConnectorConfig.from_dict({**_seed_config(key), "detail_enrichment": False})
    return ConfigurableHtmlConnector(key, url, config, entity_name="Test", default_country="Test")


def _by_title(candidates: list[OpportunityCandidate], needle: str) -> OpportunityCandidate:
    for candidate in candidates:
        if needle.lower() in (candidate.title or "").lower():
            return candidate
    raise AssertionError(f"candidate not found: {needle} in {[c.title for c in candidates]}")


# ── Shared helper: labelled close dates ─────────────────────────────────────


def test_extract_close_date_from_labels_uses_range_end():
    """`Submissão ... : X a Y` → la fecha que cierra el envío es Y."""
    close = connectors_common.extract_close_date_from_labels(
        "Lançamento do edital: 26/02/2026 Submissão de propostas on-line: 26/02/2026 a 27/03/2026"
    )
    assert close is not None
    assert close.date() == date(2026, 3, 27)

    close_pt = connectors_common.extract_close_date_from_labels(
        "Inscrições: 26/10/2026 a 08/12/2026"
    )
    assert close_pt is not None
    assert close_pt.date() == date(2026, 12, 8)


def test_extract_close_date_from_labels_ignores_unlabelled_later_dates():
    """La fecha retificada (última del rango) gana; el resultado no contamina."""
    text = (
        "Submissão de propostas online: 20/10/2026 a 08/11/2026 13/11/2026 "
        "Divulgação do resultado preliminar: a partir de 24/11/2026"
    )
    close = connectors_common.extract_close_date_from_labels(text)
    assert close is not None
    assert close.date() == date(2026, 11, 13)


def test_extract_close_date_from_labels_returns_none_without_date():
    assert connectors_common.extract_close_date_from_labels("Cierre: por confirmar") is None
    assert connectors_common.extract_close_date_from_labels("") is None


def test_count_close_label_hits_separates_card_from_list():
    """Una tarjeta tiene una etiqueta; un contenedor de listado tiene varias."""
    card = "Cierre: 25 Sep 2026"
    listing = "Cierre: 25 Sep 2026 Cierre: 22 May 2026 Cierre: 09 Jun 2026"
    assert connectors_common.count_close_label_hits(card) == 1
    assert connectors_common.count_close_label_hits(listing) == 3
    # "Fecha de cierre" es una sola etiqueta, no dos.
    assert connectors_common.count_close_label_hits("Fecha de cierre: 1/2/2027") == 1


# ── lundbeck-foundation (heading list) ──────────────────────────────────────


class _FrozenNow(datetime):
    """``datetime`` whose ``now()`` stands still on the fixture's capture day.

    The heading-list connector drops cards whose labelled close date has
    already passed, so parsing a November-2026 fixture against the real clock
    silently loses the card once that month ends. The fixture is the real
    markup captured 2026-11-18: pin it instead of moving the expectation.
    """

    @classmethod
    def now(cls, tz=None):  # noqa: ANN206
        frozen = datetime(2026, 11, 18, 12, 0, 0)
        return frozen.replace(tzinfo=tz) if tz is not None else frozen


@pytest.mark.asyncio
async def test_lundbeck_card_deadline_becomes_close_date(monkeypatch):
    monkeypatch.setattr("app.connectors.heading_list_html.datetime", _FrozenNow)
    candidates = await _lundbeck().parse(
        _raw("lundbeck-foundation", LUNDBECK_URL, "lundbeck_apply_grants_calls.html")
    )
    card = _by_title(candidates, "LF Early-Career Clinician Scientist")
    assert card.close_date is not None
    assert card.close_date.date() == date(2026, 11, 19)


@pytest.mark.asyncio
async def test_lundbeck_multi_deadline_card_is_not_guessed():
    """`In 2026, the deadlines are February 3, ...` no da una fecha ISO: None."""
    candidates = await _lundbeck().parse(
        _raw("lundbeck-foundation", LUNDBECK_URL, "lundbeck_apply_grants_calls.html")
    )
    card = _by_title(candidates, "Start-Up Programme")
    assert card.close_date is None
    assert CLOSE_UNKNOWN in (card.topics or [])


@pytest.mark.asyncio
async def test_lundbeck_opens_only_card_sets_open_date():
    candidates = await _lundbeck().parse(
        _raw("lundbeck-foundation", LUNDBECK_URL, "lundbeck_apply_grants_calls.html")
    )
    card = _by_title(candidates, "The Brain Prize")
    assert card.close_date is None
    assert card.open_date is not None
    assert card.open_date.date() == date(2027, 5, 1)


@pytest.mark.asyncio
async def test_lundbeck_preserves_date_already_in_heading_parent():
    """PRESERVE: el camino previo (fecha en el texto del padre) sigue funcionando."""
    html = """<html><body><div class="card">
      <h3><a href="/grants/velux-scheme">Velux Young Investigator Scheme</a></h3>
      <p>Application deadline 15 March 2027</p>
    </div></body></html>"""
    raw = RawSourceResult(
        source_key="velux-foundation", url="https://veluxfoundations.dk/en", content=html
    )
    connector = HeadingListHtmlConnector(
        "velux-foundation",
        "https://veluxfoundations.dk/en",
        entity_name="Velux",
        default_country="Denmark",
        allowed_domains=["veluxfoundations.dk"],
    )
    candidates = await connector.parse(raw)
    card = _by_title(candidates, "Velux Young Investigator")
    assert card.close_date is not None
    assert card.close_date.date() == date(2027, 3, 15)


# ── faperj-brasil (configurable html) ───────────────────────────────────────


@pytest.mark.asyncio
async def test_faperj_submission_range_end_is_close_date():
    connector = _configurable("faperj-brasil", FAPERJ_URL)
    candidates = await connector.parse(
        _raw("faperj-brasil", FAPERJ_URL, "faperj_editais_cronograma.html")
    )
    edital = _by_title(candidates, "Edital FAPERJ Nº 05/2026")
    assert edital.close_date is not None
    assert edital.close_date.date() == date(2026, 3, 27)


@pytest.mark.asyncio
async def test_faperj_retified_range_uses_last_date():
    connector = _configurable("faperj-brasil", FAPERJ_URL)
    candidates = await connector.parse(
        _raw("faperj-brasil", FAPERJ_URL, "faperj_editais_cronograma.html")
    )
    edital = _by_title(candidates, "Edital FAPERJ Nº 31/2026")
    assert edital.close_date is not None
    assert edital.close_date.date() == date(2026, 11, 13)


@pytest.mark.asyncio
async def test_configurable_without_date_labels_keeps_previous_behaviour():
    """PRESERVE: sin `date_labels` declaradas el conector no mira la tarjeta."""
    config = HtmlConnectorConfig.from_dict(
        {
            "list_selectors": ["a[href*='becas-al-extranjero']"],
            "title_selectors": ["a"],
            "link_selectors": ["a"],
            "content_selectors": ["main"],
            "date_labels": [""],  # placeholder requerido por la dataclass
            "detail_enrichment": False,
        }
    )
    connector = ConfigurableHtmlConnector("fixture-no-labels", SECIHTI_URL, config)
    raw = RawSourceResult(
        source_key="fixture-no-labels",
        url=SECIHTI_URL,
        content=_fixture("secihti_becas_cards.html"),
    )
    candidates = await connector.parse(raw)
    assert candidates
    assert all(candidate.close_date is None for candidate in candidates)


# ── secihti-mexico-* (configurable html) ────────────────────────────────────


@pytest.mark.asyncio
async def test_secihti_cierre_from_card_becomes_close_date():
    connector = _configurable("secihti-mexico-becas-extranjero", SECIHTI_URL)
    candidates = await connector.parse(
        _raw("secihti-mexico-becas-extranjero", SECIHTI_URL, "secihti_becas_cards.html")
    )
    japan = _by_title(candidates, "Estancias Técnicas en Japón")
    assert japan.close_date is not None
    assert japan.close_date.date() == date(2026, 9, 25)
    posgrado = _by_title(candidates, "Becas de Posgrado en Ciencia y Humanidades")
    assert posgrado.close_date is not None
    assert posgrado.close_date.date() == date(2026, 5, 22)


@pytest.mark.asyncio
async def test_card_without_labelled_close_marks_unknown():
    """Sin etiqueta con fecha → None + marca, nunca la fecha de publicación."""
    html = """<html><body><section class="corpo-interna">
      <p><strong><a href="https://www.faperj.br/rp/downloads/Edital_Sin_Fecha.pdf">
      Edital FAPERJ Nº 99/2026 – Programa sin cronograma</a></strong><br>
      <em>Publicado em DO em 12/02/2026</em></p>
    </section></body></html>"""
    connector = _configurable("faperj-brasil", FAPERJ_URL)
    raw = RawSourceResult(source_key="faperj-brasil", url=FAPERJ_URL, content=html)
    candidates = await connector.parse(raw)
    card = _by_title(candidates, "Edital FAPERJ Nº 99/2026")
    assert card.close_date is None
    assert CLOSE_UNKNOWN in (card.topics or [])


# ── inct-brasil (generic html + card labels) ────────────────────────────────


@pytest.mark.asyncio
async def test_inct_inscricoes_range_end_is_close_date():
    connector = GenericHtmlConnector("inct-brasil", INCT_URL, card_date_labels=("Inscrições",))
    candidates = await connector.parse(_raw("inct-brasil", INCT_URL, "inct_chamadas_cards.html"))
    assert candidates
    dates = {c.close_date.date() for c in candidates if c.close_date}
    assert date(2026, 12, 8) in dates
    assert date(2027, 3, 12) in dates


@pytest.mark.asyncio
async def test_generic_html_without_card_labels_keeps_previous_behaviour():
    """PRESERVE: el conector genérico por defecto no camina a la tarjeta."""
    connector = GenericHtmlConnector("inct-brasil", INCT_URL)
    candidates = await connector.parse(_raw("inct-brasil", INCT_URL, "inct_chamadas_cards.html"))
    assert candidates
    assert all(candidate.close_date is None for candidate in candidates)


# ── Guard: la fecha autoritativa no se pisa después de thin_fill ────────────


def test_authoritative_close_date_survives_thin_fill():
    """La fecha extraída de la etiqueta del listado manda sobre el barrido genérico.

    `thin_fill_candidates` vuelve a barrer el texto; si la fecha ya está puesta
    no la reemplaza (mutar ese guard hace fallar este test).
    """
    candidate = OpportunityCandidate(
        title="Chamada Pública CNPq/Petrobras N° 31/2026",
        entity="CNPq",
        country="Brazil",
        official_url="https://www.gov.br/cnpq/pt-br/chamadas/chamada-31-2026",
        raw_text="Inscrições: 26/10/2026 a 08/12/2026 Cierre: 30/07/2027",
        close_date=connectors_common.parse_date_text("08/12/2026"),
    )
    # The generic sweep would read the unrelated labelled date in raw_text.
    extracted = connectors_common.extract_page_fields(text=candidate.raw_text)
    extracted_close = extracted["close_date"]
    assert isinstance(extracted_close, datetime)
    assert extracted_close.date() == date(2027, 7, 30)

    filled = connectors_common.thin_fill_candidates([candidate])[0]
    assert filled.close_date is not None
    assert filled.close_date.date() == date(2026, 12, 8)
