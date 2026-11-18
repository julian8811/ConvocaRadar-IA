"""Tests de los conectores del lote B3 (agencias científicas, S2 del feature).

Cobertura por fuente: registro y catálogo, `allowed_domains` sin hosts de
terceros, origen del transporte (tabla HTML, tarjeta + ficha, listado Drupal,
archivo WordPress, tablero de la NRF), parse offline contra el fixture
versionado y la regla de fechas que costó caro en B1/B2: la fecha autoritativa
se **restaura después** de `thin_fill_candidates`, así que la fecha de
publicación, de apertura o cualquier fecha del texto nunca se promueve a
cierre. Sin día de cierre publicado: `close_date=None` + marca
`close-date-unknown`.

Cero red: cada `parse` corre contra un fixture derivado del payload real (ver
la cabecera de cada fixture para su procedencia).
"""

from __future__ import annotations

import ast
from datetime import date
from pathlib import Path

import pytest

from app.connectors.base import OpportunityCandidate
from app.connectors.icgeb import SOURCE_KEY as ICGEB_KEY
from app.connectors.icgeb import IcgebConnector, is_call_url as icgeb_is_call_url
from app.connectors.icmr import SOURCE_KEY as ICMR_KEY
from app.connectors.icmr import IcmrIndiaConnector, is_document_url, parse_call_date
from app.connectors.ies_ed import SOURCE_KEY as IES_KEY
from app.connectors.ies_ed import IesEdConnector, is_rfa_url, parse_deadline
from app.connectors.neh import SOURCE_KEY as NEH_KEY
from app.connectors.neh import NehGrantsConnector, is_program_url, parse_short_date
from app.connectors.nrf_korea import SOURCE_KEY as NRFK_KEY
from app.connectors.nrf_korea import NrfKoreaConnector, detail_url, is_post_url
from app.connectors.registry import get_connector

FIXTURES = Path(__file__).parent / "fixtures"
SEED_PATH = Path(__file__).parents[1] / "app" / "db" / "seed.py"

BASE = {
    ICMR_KEY: "https://www.icmr.gov.in/call-for-proposals",
    NRFK_KEY: "https://eng.nrf.re.kr/page/62a7fecb-959a-4dcb-80ff-11dcd9913d1e",
    ICGEB_KEY: "https://www.icgeb.org/grants/",
    IES_KEY: "https://ies.ed.gov/funding",
    NEH_KEY: "https://www.neh.gov/grants/listing",
}

CONNECTOR_CLASSES = {
    ICMR_KEY: IcmrIndiaConnector,
    NRFK_KEY: NrfKoreaConnector,
    ICGEB_KEY: IcgebConnector,
    IES_KEY: IesEdConnector,
    NEH_KEY: NehGrantsConnector,
}

DETAIL_SAMPLE = {
    ICMR_KEY: (
        "https://www.icmr.gov.in/icmrobject/uploads/Call/"
        "1794824067_icmr-eoi-27-fevertrackerapp_2026.pdf"
    ),
    NRFK_KEY: detail_url("bb73e9d3-24a2-4837-86e5-7697ba64e06b"),
    ICGEB_KEY: (
        "https://www.icgeb.org/grants/"
        "icgeb-comstech-research-grants-2026-crp-collaborative-research-programme/"
    ),
    IES_KEY: "https://ies.ed.gov/funding/grants/2027/seedlings-scale-grants-program-84-305j",
    NEH_KEY: "https://www.neh.gov/grants/public/public-humanities-projects",
}


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def seed_entries() -> dict[str, dict[str, object]]:
    """Read ``source_definitions`` from seed.py without importing the app."""
    tree = ast.parse(SEED_PATH.read_text(encoding="utf-8"))
    entries: dict[str, dict[str, object]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
        if "source_definitions" not in targets:
            continue
        for element in getattr(node.value, "elts", []):
            try:
                value = ast.literal_eval(element)
            except ValueError:
                continue
            if isinstance(value, dict) and "key" in value:
                entries[str(value["key"])] = value
    return entries


# ── registro y catálogo ───────────────────────────────────────────────────


@pytest.mark.parametrize("source_key", sorted(CONNECTOR_CLASSES))
def test_connector_is_registered(source_key: str) -> None:
    assert isinstance(get_connector(source_key), CONNECTOR_CLASSES[source_key])


@pytest.mark.parametrize("source_key", sorted(CONNECTOR_CLASSES))
def test_seed_entry_matches_connector(source_key: str) -> None:
    """Cada conector tiene entrada de seed con su base_url y sólo hosts propios."""
    entry = seed_entries()[source_key]
    assert entry["base_url"] == BASE[source_key]
    assert entry["scraping_frequency"] == "daily"
    domains = entry["allowed_domains"]
    assert isinstance(domains, list) and domains
    host = BASE[source_key].split("/")[2]
    assert host in domains, (host, domains)
    # Ningún host de terceros: cada dominio permitido es el host real, su
    # variante con "www." o la raíz del mismo organismo.
    root = host.removeprefix("www.")
    for domain in domains:
        assert isinstance(domain, str)
        normalized = domain.removeprefix("www.")
        assert (
            normalized == root or root.endswith("." + normalized) or normalized.endswith("." + root)
        ), (domain, host)


@pytest.mark.parametrize("source_key", sorted(CONNECTOR_CLASSES))
def test_verified_sources_are_enabled(source_key: str) -> None:
    """Las cinco fuentes se verificaron en vivo el 2026-11-17."""
    assert seed_entries()[source_key]["enabled"] is True


@pytest.mark.parametrize("source_key", sorted(CONNECTOR_CLASSES))
def test_factory_builds_the_connector_from_its_seed_row(source_key: str) -> None:
    """El pipeline construye el conector dedicado, no el genérico por source_type."""
    from app.connectors.factory import connector_for

    entry = seed_entries()[source_key]
    connector = connector_for(
        source_key,
        str(entry["base_url"]),
        str(entry["source_type"]),
        entity_name=str(entry["name"]),
        default_country=str(entry["country"]),
        default_categories=list(entry["category"]),  # type: ignore[arg-type]
    )
    assert isinstance(connector, CONNECTOR_CLASSES[source_key])


def test_preexisting_sources_still_build_after_this_batch() -> None:
    """PRESERVE: las claves de los lotes anteriores siguen resolviendo."""
    from app.connectors.factory import connector_for

    entries = seed_entries()
    for key in ("ncn-poland", "tubitak-turkey", "samrc-southafrica", "vr-sweden"):
        entry = entries[key]
        connector = connector_for(key, str(entry["base_url"]), str(entry["source_type"]))
        assert connector.source_key == key


def test_not_integrated_sources_have_no_seed_entry() -> None:
    """Duplicado y fuentes sin convocatoria fechada: sin fila de catálogo.

    - `ec-research-portal` solapa con `horizon-europe-sedia` (misma API de
      búsqueda de la CE) y no publica convocatorias propias.
    - `caixa-research` sirve el listado detrás de un challenge de Cloudflare.
    - `gpekix` y `mric-mauritius` no publican listado de convocatorias con
      fecha de cierre.
    """
    entries = seed_entries()
    for key in (
        "ec-research-portal",
        "caixa-research",
        "gpe-kix",
        "mric-mauritius",
    ):
        assert key not in entries


@pytest.mark.parametrize("source_key", sorted(CONNECTOR_CLASSES))
@pytest.mark.asyncio
async def test_validate_accepts_own_sheet_and_rejects_foreign(source_key: str) -> None:
    connector = CONNECTOR_CLASSES[source_key]()
    good = OpportunityCandidate(
        title="Call for proposals 2027",
        entity="agency",
        country="country",
        official_url=DETAIL_SAMPLE[source_key],
    )
    assert (await connector.validate(good)).ok is True
    foreign = OpportunityCandidate(
        title="Call for proposals 2027",
        entity="agency",
        country="country",
        official_url="https://example.com/funding/opportunity-2027/",
    )
    assert (await connector.validate(foreign)).ok is False
    missing = OpportunityCandidate(
        title="",
        entity="agency",
        country="country",
        official_url=DETAIL_SAMPLE[source_key],
    )
    assert (await connector.validate(missing)).ok is False


@pytest.mark.parametrize("source_key", sorted(CONNECTOR_CLASSES))
@pytest.mark.asyncio
async def test_validate_rejects_the_listing_page(source_key: str) -> None:
    connector = CONNECTOR_CLASSES[source_key]()
    listing = OpportunityCandidate(
        title="Listing",
        entity="agency",
        country="country",
        official_url=BASE[source_key],
    )
    assert (await connector.validate(listing)).ok is False


# ── ICMR India ────────────────────────────────────────────────────────────


def test_icmr_parse_reads_the_last_date_cell() -> None:
    candidates = IcmrIndiaConnector().parse_html(
        fixture("icmr_call_for_proposals.html"), BASE[ICMR_KEY]
    )
    by_id = {candidate.external_id: candidate for candidate in candidates}
    assert len(candidates) == 4
    fever = by_id["1794824067_icmr-eoi-27-fevertrackerapp_2026"]
    assert fever.close_date is not None and fever.close_date.date() == date(2026, 12, 7)
    # La fecha del encabezado ("Last date of submission") se documenta, no decide.
    assert fever.title.startswith("Invitation for Expression of Interest")
    anveshan = by_id["1793963029_1_smallanveshangrants2027"]
    assert anveshan.close_date is not None and anveshan.close_date.date() == date(2027, 1, 20)


def test_icmr_third_party_apply_link_is_never_the_official_url() -> None:
    """`epms.icmr.org.in` es el portal de postulación: host ajeno, no fuente."""
    candidates = IcmrIndiaConnector().parse_html(
        fixture("icmr_call_for_proposals.html"), BASE[ICMR_KEY]
    )
    for candidate in candidates:
        assert candidate.official_url.startswith("https://www.icmr.gov.in/icmrobject/uploads/Call/")
        assert "epms.icmr.org.in" not in candidate.official_url


def test_icmr_row_without_a_dated_cell_is_marked() -> None:
    """Sin celda `Last Date` no hay cierre: nunca la fecha del título."""
    html = (
        '<html><body><table class="table"><tbody><tr><td>9</td>'
        "<td>Call for proposals (Last date of submission: December 07, 2026)</td>"
        "<td></td><td></td>"
        '<td><a class="descView__link" href="https://www.icmr.gov.in/icmrobject/uploads/Call/9_call.pdf">'
        "Open Document</a></td></tr></tbody></table></body></html>"
    )
    candidates = IcmrIndiaConnector().parse_html(html, BASE[ICMR_KEY])
    assert len(candidates) == 1
    assert candidates[0].close_date is None
    assert "close-date-unknown" in candidates[0].topics


def test_icmr_row_without_a_document_is_dropped() -> None:
    html = (
        '<html><body><table class="table"><tbody><tr><td>10</td>'
        "<td>Call for proposals without document</td><td>Dec. 7, 2026</td>"
        "<td></td><td></td></tr></tbody></table></body></html>"
    )
    assert IcmrIndiaConnector().parse_html(html, BASE[ICMR_KEY]) == []


def test_icmr_call_date_normalizes_month_abbreviations() -> None:
    assert parse_call_date("Dec. 7, 2026") == date(2026, 12, 7)
    assert parse_call_date("Nov. 25, 2026") == date(2026, 11, 25)
    assert parse_call_date("Jan. 20, 2027") == date(2027, 1, 20)
    assert parse_call_date("") is None
    assert parse_call_date("Rolling") is None


def test_icmr_document_url_needs_the_call_prefix() -> None:
    assert is_document_url("https://www.icmr.gov.in/icmrobject/uploads/Call/1_x.pdf") is True
    assert is_document_url("https://www.icmr.gov.in/call-for-proposals") is False
    assert is_document_url("https://epms.icmr.org.in/") is False


# ── IES (Institute of Education Sciences) ─────────────────────────────────


def ies_details() -> dict[str, str]:
    return {
        "https://ies.ed.gov/funding/grants/2027/seedlings-scale-grants-program-84-305j": fixture(
            "ies_ed_rfa_open.html"
        ),
        "https://ies.ed.gov/funding/grants/2027/using-longitudinal-data-support-state-education-policymaking-special-education-84-324s": fixture(
            "ies_ed_rfa_closed.html"
        ),
    }


def test_ies_parse_keeps_open_rfas_and_drops_closed_ones() -> None:
    candidates = IesEdConnector().parse_html(
        fixture("ies_ed_funding.html"), BASE[IES_KEY], ies_details()
    )
    by_id = {candidate.external_id: candidate for candidate in candidates}
    # La ficha de 84.324S se declara `Closed`: no produce candidato.
    assert set(by_id) == {
        "seedlings-scale-grants-program-84-305j",
        "transformative-research-special-education-84-324t",
    }
    seedlings = by_id["seedlings-scale-grants-program-84-305j"]
    assert seedlings.close_date is not None and seedlings.close_date.date() == date(2026, 12, 11)
    # El `Letter of intent due` (29 Oct 2026) se documenta y jamás es el cierre.
    assert "Oct 29, 2026" in (seedlings.summary or "")
    assert seedlings.close_date.date() != date(2026, 10, 29)


def test_ies_card_without_detail_page_is_marked() -> None:
    candidates = IesEdConnector().parse_html(fixture("ies_ed_funding.html"), BASE[IES_KEY], {})
    assert len(candidates) == 3
    for candidate in candidates:
        assert candidate.close_date is None
        assert "close-date-unknown" in candidate.topics


def test_ies_detail_without_deadline_is_marked() -> None:
    """Una ficha abierta sin bloque `Application deadline` no inventa fecha."""
    detail = (
        '<html><body><section class="node node--type-rfa ies-hero">'
        '<span class="ies-hero__status">Open</span>'
        '<h1 class="ies-hero__heading">RFA without a deadline</h1>'
        '<div class="ies-hero__value-pair ies-hero__value-pair--secondary '
        'ies-hero__value-pair--intent-date"><span class="ies-hero__label">Letter of intent due:</span>'
        '<span class="ies-hero__value">Oct 29, 2026</span></div>'
        "</section></body></html>"
    )
    html = (
        '<html><body><div class="ies-dynamic-content__item ies-dynamic-content__item--rfa">'
        '<h3 class="ies-dynamic-content__heading">RFA without a deadline</h3>'
        '<a class="ies-callout-link" href="/funding/grants/2027/rfa-without-a-deadline">View more</a>'
        "</div></body></html>"
    )
    candidates = IesEdConnector().parse_html(
        html,
        BASE[IES_KEY],
        {"https://ies.ed.gov/funding/grants/2027/rfa-without-a-deadline": detail},
    )
    assert len(candidates) == 1
    assert candidates[0].close_date is None
    assert "close-date-unknown" in candidates[0].topics


def test_ies_deadline_parser_keeps_the_day_only() -> None:
    assert parse_deadline("Dec 11, 2026 11:59:59 PM EST") == date(2026, 12, 11)
    assert parse_deadline("Oct 01, 2026 11:59:59 PM EDT") == date(2026, 10, 1)
    assert parse_deadline("Rolling") is None
    assert parse_deadline("") is None


def test_ies_rfa_url_shape() -> None:
    assert is_rfa_url(
        "https://ies.ed.gov/funding/grants/2027/seedlings-scale-grants-program-84-305j"
    )
    assert not is_rfa_url("https://ies.ed.gov/funding/grants")
    assert not is_rfa_url("https://ies.ed.gov/funding")


# ── NEH (National Endowment for the Humanities) ────────────────────────────


def test_neh_parse_reads_teaser_deadlines() -> None:
    candidates = NehGrantsConnector().parse_html(fixture("neh_grants_listing.html"), BASE[NEH_KEY])
    by_id = {candidate.external_id: candidate for candidate in candidates}
    assert len(candidates) == 4
    assert by_id["national-garden-american-heroes-statues"].close_date is not None
    assert by_id["national-garden-american-heroes-statues"].close_date.date() == date(2025, 7, 1)
    projects = by_id["public-humanities-projects"]
    assert projects.close_date is not None and projects.close_date.date() == date(2026, 12, 16)
    assert projects.eligible_applicants == ["Organizations"]
    assert projects.official_url == "https://www.neh.gov/grants/public/public-humanities-projects"


def test_neh_teaser_without_a_deadline_is_marked() -> None:
    html = (
        '<html><body><article class="grant-teaser">'
        '<div class="grant-teaser__date"><span>Rolling</span></div>'
        '<div class="grant-teaser__content">'
        '<h5 class="grant-teaser__title"><a href="/grants/research/rolling-program">'
        "<p>Rolling program</p></a></h5>"
        '<div class="grant-teaser__field">Organizations</div></div></article></body></html>'
    )
    candidates = NehGrantsConnector().parse_html(html, BASE[NEH_KEY])
    assert len(candidates) == 1
    assert candidates[0].close_date is None
    assert "close-date-unknown" in candidates[0].topics


def test_neh_short_date_is_century_guarded() -> None:
    assert parse_short_date("7/1/25") == date(2025, 7, 1)
    assert parse_short_date("1/13/27") == date(2027, 1, 13)
    assert parse_short_date("12/9/26") == date(2026, 12, 9)
    assert parse_short_date("Rolling") is None
    assert parse_short_date("2/30/27") is None


def test_neh_program_url_shape() -> None:
    assert is_program_url("https://www.neh.gov/grants/public/public-humanities-projects")
    assert is_program_url("https://www.neh.gov/program/celebrate-america")
    assert not is_program_url("https://www.neh.gov/grants/listing")


# ── ICGEB ─────────────────────────────────────────────────────────────────


def icgeb_details() -> dict[str, str]:
    return {
        "https://www.icgeb.org/grants/icgeb-biotechnet-grants-2026-crp-collaborative-research-programme/": fixture(
            "icgeb_grant_detail.html"
        ),
        "https://www.icgeb.org/fellowships/arturo-falaschi-postdoctoral-fellowships-september-2026/": fixture(
            "icgeb_fellowship_detail.html"
        ),
    }


def test_icgeb_parse_reads_both_archives() -> None:
    pages = [fixture("icgeb_grants_archive.html"), fixture("icgeb_fellowship_archive.html")]
    candidates = IcgebConnector().parse_archives(pages, BASE[ICGEB_KEY], icgeb_details())
    by_id = {candidate.external_id: candidate for candidate in candidates}
    assert len(candidates) == 5
    assert "icgeb-biotechnet-grants-2026-crp-collaborative-research-programme" in by_id
    fellowship = by_id["arturo-falaschi-postdoctoral-fellowships-september-2026"]
    assert fellowship.close_date is not None and fellowship.close_date.date() == date(2026, 9, 30)


def test_icgeb_full_application_deadline_is_the_close() -> None:
    """Dos plazos etiquetados: el cierre es el último (full application)."""
    pages = [fixture("icgeb_fellowship_archive.html")]
    candidates = IcgebConnector().parse_archives(pages, BASE[ICGEB_KEY], icgeb_details())
    fellowship = next(
        c
        for c in candidates
        if c.external_id == "arturo-falaschi-postdoctoral-fellowships-september-2026"
    )
    assert fellowship.close_date is not None and fellowship.close_date.date() == date(2026, 9, 30)
    assert "14 August 2026" in fellowship.summary
    assert fellowship.close_date.date() != date(2026, 8, 14)


def test_icgeb_archive_status_class_is_not_a_close_date() -> None:
    """El `records-closed` del archivo no decide: sin ficha, cierre desconocido."""
    pages = [fixture("icgeb_grants_archive.html")]
    candidates = IcgebConnector().parse_archives(pages, BASE[ICGEB_KEY], {})
    assert len(candidates) == 2
    for candidate in candidates:
        assert candidate.close_date is None
        assert "close-date-unknown" in candidate.topics


def test_icgeb_detail_without_label_is_marked() -> None:
    detail = (
        '<html><body><article><h1 class="single-title">Fellowship without a closing line</h1>'
        '<div class="entry-content"><p class="wp-block-paragraph">'
        "Applications are evaluated on a rolling basis from 1 March 2027."
        "</p></div></article></body></html>"
    )
    pages = [fixture("icgeb_fellowship_archive.html")]
    candidates = IcgebConnector().parse_archives(
        pages,
        BASE[ICGEB_KEY],
        {
            "https://www.icgeb.org/fellowships/icgeb-south-african-women-in-biotechnology-programme-sawbp-phd-fellowship-call/": detail
        },
    )
    by_id = {candidate.external_id: candidate for candidate in candidates}
    sawbp = by_id["icgeb-south-african-women-in-biotechnology-programme-sawbp-phd-fellowship-call"]
    assert sawbp.close_date is None
    assert "close-date-unknown" in sawbp.topics


def test_icgeb_call_url_shape() -> None:
    assert icgeb_is_call_url(
        "https://www.icgeb.org/grants/icgeb-research-grants-2023crp-collaborative-research-programme/"
    )
    assert icgeb_is_call_url("https://www.icgeb.org/fellowships/smart-fellowships/")
    assert not icgeb_is_call_url("https://www.icgeb.org/grants/")
    assert not icgeb_is_call_url("https://www.icgeb.org/about-us/")


# ── NRF Korea ─────────────────────────────────────────────────────────────


def test_nrf_parse_reads_board_rows() -> None:
    candidates = NrfKoreaConnector().parse_html(fixture("nrf_korea_calls.html"), BASE[NRFK_KEY])
    by_id = {candidate.external_id: candidate for candidate in candidates}
    assert len(candidates) == 3
    first = by_id["bb73e9d3-24a2-4837-86e5-7697ba64e06b"]
    # El tablero sólo publica la fecha de publicación: nunca es el cierre.
    assert first.close_date is None
    assert "close-date-unknown" in first.topics
    assert "2026-11-05" in first.summary
    assert first.official_url == detail_url("bb73e9d3-24a2-4837-86e5-7697ba64e06b")
    assert "postKey=bb73e9d3-24a2-4837-86e5-7697ba64e06b" in first.official_url


def test_nrf_closed_flag_row_is_skipped() -> None:
    html = (
        '<html><body><div class="omks--table-list"><table><tbody><tr><td>7</td>'
        '<td class="style--align-left"><a href="javascript:;" class="table-list-link view_btn" '
        'data-post_key="11111111-2222-3333-4444-555555555555" data-post_close_yn="Y">'
        "[Call for Proposal] Finished programme</a></td>"
        '<td class="is--mobile-none">staff</td><td class="is--mobile-none">'
        '<span class="table-list-date">2026-01-02 10:00:00</span></td>'
        '<td class="is--mobile-none">12</td></tr></tbody></table></div></body></html>'
    )
    assert NrfKoreaConnector().parse_html(html, BASE[NRFK_KEY]) == []


def test_nrf_post_url_shape() -> None:
    assert is_post_url(detail_url("bb73e9d3-24a2-4837-86e5-7697ba64e06b"))
    assert not is_post_url(BASE[NRFK_KEY])
    assert not is_post_url("https://www.nrf.re.kr/main")
