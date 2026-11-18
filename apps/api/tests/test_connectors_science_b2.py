"""Tests de los conectores del lote B2 (agencias científicas y nacionales).

Cobertura por fuente (S2 del feature `fuentes-directorio-mundial`): transporte,
`allowed_domains` sin hosts de terceros, parse offline contra el fixture
versionado, `close_date`/`open_date` reales o `None` + marca `close-date-unknown`
(nunca una fecha inventada a partir de la apertura, la publicación o el inicio
del proyecto), `validate` rechazando hosts ajenos y la entrada de catálogo en
`seed.py` (leída por AST, sólo lectura).

Cero red: cada `parse` corre contra un fixture derivado del payload real (ver la
cabecera de cada fixture para su procedencia).
"""

from __future__ import annotations

import ast
from datetime import date, datetime
from pathlib import Path

import pytest

from app.connectors.aei_spain import SOURCE_KEY as AEI_KEY
from app.connectors.aei_spain import AeiSpainConnector, application_window
from app.connectors.base import OpportunityCandidate
from app.connectors.fnr import SOURCE_KEY as FNR_KEY
from app.connectors.fnr import FnrLuxembourgConnector, iso_day as fnr_iso_day
from app.connectors.forskningsradet import SOURCE_KEY as FR_KEY
from app.connectors.forskningsradet import (
    ForskningsradetNorwayConnector,
    iso_day as fr_iso_day,
)
from app.connectors.frs_fnrs import SOURCE_KEY as FNRS_KEY
from app.connectors.frs_fnrs import FrsFnrsBelgiumConnector
from app.connectors.nrf_kenya import SOURCE_KEY as NRF_KEY
from app.connectors.nrf_kenya import NrfKenyaConnector, deadline_segment as nrf_deadline_segment
from app.connectors.registry import get_connector
from app.connectors.research_ireland import SOURCE_KEY as RI_KEY
from app.connectors.research_ireland import (
    ResearchIrelandConnector,
    deadline_segment as ri_deadline_segment,
)
from app.connectors.samrc import SOURCE_KEY as SAMRC_KEY
from app.connectors.samrc import SamrcConnector
from app.connectors.sshrc import SOURCE_KEY as SSHRC_KEY
from app.connectors.sshrc import (
    SshrcCanadaConnector,
    module_payload,
    next_competition,
)
from app.connectors.vr_sweden import SOURCE_KEY as VR_KEY
from app.connectors.vr_sweden import (
    VrSwedenConnector,
    select_call_urls,
    window_dates as vr_window_dates,
)

FIXTURES = Path(__file__).parent / "fixtures"
SEED_PATH = Path(__file__).parents[1] / "app" / "db" / "seed.py"

BASE = {
    FNR_KEY: "https://www.fnr.lu/wp-json/fnr/funding",
    FR_KEY: "https://www.forskningsradet.no/en/call-for-proposals/",
    FNRS_KEY: "https://www.frs-fnrs.be/fr/financements",
    RI_KEY: "https://www.researchireland.ie/funding/",
    NRF_KEY: "https://www.nrf.go.ke/category/grants-and-calls/feed/",
    SSHRC_KEY: (
        "https://sshrc-crsh.canada.ca/documents/json/funding/opportunities/opportunities.js"
    ),
    AEI_KEY: "https://www.aei.gob.es/convocatorias/buscador-convocatorias?status=1",
    SAMRC_KEY: "https://www.samrc.ac.za/funding/self-initiated-research",
    VR_KEY: "https://www.vr.se/soka-finansiering/utlysningar-och-beslut.html",
}

CONNECTOR_CLASSES = {
    FNR_KEY: FnrLuxembourgConnector,
    FR_KEY: ForskningsradetNorwayConnector,
    FNRS_KEY: FrsFnrsBelgiumConnector,
    RI_KEY: ResearchIrelandConnector,
    NRF_KEY: NrfKenyaConnector,
    SSHRC_KEY: SshrcCanadaConnector,
    AEI_KEY: AeiSpainConnector,
    SAMRC_KEY: SamrcConnector,
    VR_KEY: VrSwedenConnector,
}

# URL de listado que `validate` debe rechazar. Para SAMRC no es `base_url`
# (que apunta a una ficha), sino uno de sus hubs sin tabla de convocatoria.
LISTING_SAMPLE = {
    SAMRC_KEY: "https://www.samrc.ac.za/funding/request-for-applications",
}

DETAIL_SAMPLE = {
    FNR_KEY: "https://www.fnr.lu/funding-instruments/afdoc/",
    FR_KEY: "https://www.forskningsradet.no/en/call-for-proposals/2026/support-for-events/",
    FNRS_KEY: "https://www.frs-fnrs.be/fr/financements/biodiversa-appel-2627-novel-ecosystems-biodiversity-socio-ecological-consequences-and",
    RI_KEY: "https://www.researchireland.ie/funding/cyber-security/",
    NRF_KEY: "https://www.nrf.go.ke/call-for-research-proposals/",
    SSHRC_KEY: "https://sshrc-crsh.canada.ca/en/funding/opportunities/connection-grants/2027/competition.aspx",
    AEI_KEY: "https://www.aei.gob.es/convocatorias/buscador-convocatorias/ayudas-contratos-juan-cierva-2026",
    SAMRC_KEY: "https://www.samrc.ac.za/funding/self-initiated-research",
    VR_KEY: "https://www.vr.se/soka-finansiering/utlysningar/2026-10-19-projektbidrag-for-internationella-samarbeten-inom-halsoforskning-era4health.html",
}

# Fecha de referencia de los tests: los fixtures se capturaron el 2026-11-17.
NOW = datetime(2026, 11, 17)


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
    # variante con "www." o el alias del mismo organismo (mismo primer label,
    # como sshrc-crsh.gc.ca → sshrc-crsh.canada.ca), nunca un CDN ni agregador.
    root = host.removeprefix("www.")
    agency_label = root.split(".")[0]
    for domain in domains:
        assert isinstance(domain, str)
        normalized = domain.removeprefix("www.")
        assert (
            normalized == root
            or normalized == root.split(".", 1)[1]
            or (normalized.startswith(agency_label + "."))
        ), (domain, host)


@pytest.mark.parametrize("source_key", sorted(CONNECTOR_CLASSES))
def test_verified_sources_are_enabled(source_key: str) -> None:
    """Las nueve fuentes se verificaron en vivo el 2026-11-17."""
    entry = seed_entries()[source_key]
    assert entry["enabled"] is True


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
    """PRESERVE: las claves del lote anterior siguen resolviendo por el registry.

    Este lote sólo añade imports en ``factory.py`` y entradas en ``seed.py``; el
    cableado de las fuentes ya existentes no puede cambiar.
    """
    from app.connectors.factory import connector_for

    entries = seed_entries()
    for key in ("ncn-poland", "tubitak-turkey", "anr-france", "forskningsradet-norway"):
        entry = entries[key]
        connector = connector_for(key, str(entry["base_url"]), str(entry["source_type"]))
        assert connector.source_key == key


@pytest.mark.parametrize("source_key", sorted(CONNECTOR_CLASSES))
@pytest.mark.asyncio
async def test_validate_accepts_own_sheet_and_rejects_foreign(source_key: str) -> None:
    connector = CONNECTOR_CLASSES[source_key]()
    good = OpportunityCandidate(
        title="Call for proposals 2026",
        entity="agency",
        country="country",
        official_url=DETAIL_SAMPLE[source_key],
    )
    assert (await connector.validate(good)).ok is True
    foreign = OpportunityCandidate(
        title="Call for proposals 2026",
        entity="agency",
        country="country",
        official_url="https://example.com/funding/opportunity-2026/",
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
        official_url=LISTING_SAMPLE.get(source_key, BASE[source_key]),
    )
    assert (await connector.validate(listing)).ok is False


# ── FNR Luxembourg ────────────────────────────────────────────────────────


def test_fnr_parse_keeps_status_deadline_and_start() -> None:
    connector = FnrLuxembourgConnector()
    candidates = connector.parse_payload(fixture("fnr_funding.json"), BASE[FNR_KEY])
    by_id = {candidate.external_id: candidate for candidate in candidates}
    # El fixture trae 4 instrumentos: 3 abiertos y CORE, que el endpoint declara
    # "Closed" y por tanto no produce candidato.
    assert set(by_id) == {"afdoc", "joint-call-defence", "inter"}
    afdoc = by_id["afdoc"]
    assert afdoc.open_date is not None and afdoc.open_date.date() == date(2026, 9, 16)
    assert afdoc.close_date is not None and afdoc.close_date.date() == date(2026, 11, 25)
    # deadline_2 (fase 2) se documenta pero nunca sustituye al cierre.
    assert "2027-04-28" in afdoc.summary
    assert afdoc.official_url == "https://www.fnr.lu/funding-instruments/afdoc/"
    defence = by_id["joint-call-defence"]
    assert defence.close_date is not None and defence.close_date.date() == date(2026, 12, 11)


def test_fnr_open_instrument_without_deadline_is_marked() -> None:
    """INTER está abierto sin `deadline`: None + marca, no la fecha de apertura."""
    candidates = FnrLuxembourgConnector().parse_payload(fixture("fnr_funding.json"), BASE[FNR_KEY])
    inter = next(candidate for candidate in candidates if candidate.external_id == "inter")
    assert inter.close_date is None
    assert inter.open_date is None
    assert "close-date-unknown" in inter.topics
    assert "desconocido" in inter.summary.lower()


def test_fnr_start_date_is_never_promoted_to_close() -> None:
    """El caso AKA: `thin_fill` no decide el cierre desde la fecha de apertura."""
    payload = (
        '{"fundingInstruments": [{"id": 1, "title": "Open call without a deadline",'
        ' "permalink": "https://www.fnr.lu/funding-instruments/open-call/", "status": "Open",'
        ' "start_date": "16-09-2026 02:28", "categories": [], "career_stage": {}}]}'
    )
    candidates = FnrLuxembourgConnector().parse_payload(payload, BASE[FNR_KEY])
    assert len(candidates) == 1
    assert "2026-09-16" in candidates[0].summary
    assert candidates[0].open_date is not None
    assert candidates[0].open_date.date() == date(2026, 9, 16)
    assert candidates[0].close_date is None
    assert "close-date-unknown" in candidates[0].topics


def test_fnr_iso_day_normalizes_dd_mm_yyyy() -> None:
    assert fnr_iso_day("25-11-2026 14:00") == "2026-11-25"
    assert fnr_iso_day("") is None
    assert fnr_iso_day("Open") is None
    assert fnr_iso_day("31-13-2026 10:00") is None


def test_fnr_non_json_body_yields_no_candidates() -> None:
    """Un shell de WAF es HTML: cero candidatos, nunca un candidato inventado."""
    assert FnrLuxembourgConnector().parse_payload("<html>blocked</html>", BASE[FNR_KEY]) == []


def test_fnr_payload_without_instruments_yields_nothing() -> None:
    """El endpoint sin instrumentos (o con otra forma) no inventa candidatos."""
    connector = FnrLuxembourgConnector()
    assert connector.parse_payload('{"fundingInstruments": []}', BASE[FNR_KEY]) == []
    assert connector.parse_payload('{"categories": []}', BASE[FNR_KEY]) == []


# ── Forskningsrådet ───────────────────────────────────────────────────────


def test_forskningsradet_parse_keeps_deadline_cell() -> None:
    candidates = ForskningsradetNorwayConnector().parse_html(
        fixture("forskningsradet_call_for_proposals.html"), BASE[FR_KEY]
    )
    by_id = {candidate.external_id: candidate for candidate in candidates}
    assert len(candidates) == 4
    mera = by_id["m-era-net-research-innovation-materials"]
    assert mera.close_date is not None and mera.close_date.date() == date(2026, 11, 18)
    assert mera.official_url.startswith(
        "https://www.forskningsradet.no/en/call-for-proposals/International-joint-calls/"
    )
    cgt = by_id["cell-and-gene-therapy-personalised-medicine"]
    assert cgt.close_date is not None and cgt.close_date.date() == date(2027, 1, 20)


def test_forskningsradet_open_ended_is_marked() -> None:
    """`Open-ended` no es una fecha: None + marca, sin tomar el pubDate."""
    candidates = ForskningsradetNorwayConnector().parse_html(
        fixture("forskningsradet_call_for_proposals.html"), BASE[FR_KEY]
    )
    open_ended = [c for c in candidates if "Support for Events" in c.title]
    assert len(open_ended) == 2
    for candidate in open_ended:
        assert candidate.close_date is None
        assert "close-date-unknown" in candidate.topics


def test_forskningsradet_see_result_cards_are_dropped() -> None:
    html = (
        '<html><body><div class="proposal"><div class="proposal--left">'
        '<div class="proposal--date 3"><div class="proposal--date-label">Application deadline</div>'
        '<time dateTime="Open-ended">Open-ended</time><time dateTime=""></time></div></div>'
        '<div class="proposal--right"><div class="status status--result-is-published">See Result</div>'
        '<a class="proposal--link" href="/en/call-for-proposals/2025/already-decided/">'
        '<h2 class="heading proposal--title"><span>Already decided call</span></h2></a></div></div>'
        "</body></html>"
    )
    assert ForskningsradetNorwayConnector().parse_html(html, BASE[FR_KEY]) == []


def test_forskningsradet_iso_day_needs_both_stamps() -> None:
    assert fr_iso_day("20 Jan", "2027") == "2027-01-20"
    assert fr_iso_day("14 June", "2027") == "2027-06-14"
    assert fr_iso_day("Open-ended", "") is None
    assert fr_iso_day("20 Jan", "") is None


# ── F.R.S.-FNRS ───────────────────────────────────────────────────────────


def test_frs_fnrs_parse_keeps_ouverture_and_cloture() -> None:
    candidates = FrsFnrsBelgiumConnector().parse_html(
        fixture("frs_fnrs_financements.html"), BASE[FNRS_KEY]
    )
    assert len(candidates) == 2
    water4all = next(c for c in candidates if c.title.startswith("Water4All"))
    assert water4all.open_date is not None and water4all.open_date.date() == date(2026, 9, 8)
    assert water4all.close_date is not None and water4all.close_date.date() == date(2026, 11, 18)
    assert water4all.official_url.startswith("https://www.frs-fnrs.be/fr/financements/")
    assert water4all.external_id is not None
    assert water4all.external_id.startswith("water4all")


def test_frs_fnrs_card_without_cloture_is_marked() -> None:
    html = (
        '<html><body><div class="node node--type-financing"><div class="financing-teaser__content">'
        '<h2 class="financing-teaser__title"><span class="field--name-title">Appel sans clôture</span></h2>'
        '<div class="financing-teaser__data-table"><dl><dt>Ouverture</dt><dd>'
        '<time datetime="2026-09-01T13:00:00Z">01 septembre 2026</time></dd></dl></div>'
        '<ul class="links"><li class="node-readmore">'
        '<a href="/fr/financements/appel-sans-cloture">En savoir plus</a></li></ul>'
        "</div></div></body></html>"
    )
    candidates = FrsFnrsBelgiumConnector().parse_html(html, BASE[FNRS_KEY])
    assert len(candidates) == 1
    # La apertura se conserva, pero jamás se promueve a cierre.
    assert candidates[0].open_date is not None
    assert candidates[0].open_date.date() == date(2026, 9, 1)
    assert candidates[0].close_date is None
    assert "close-date-unknown" in candidates[0].topics


def test_frs_fnrs_other_date_cells_are_not_the_close() -> None:
    """Una fecha en una celda que no es `Clôture` no puede convertirse en cierre."""
    html = (
        '<html><body><div class="node node--type-financing"><div class="financing-teaser__content">'
        '<h2 class="financing-teaser__title"><span class="field--name-title">Appel avec webinaire</span></h2>'
        '<div class="financing-teaser__data-table"><dl><dt>Périodicité</dt>'
        "<dd>Webinaire: 2027-03-15</dd></dl></div>"
        '<div class="financing-teaser__data-table"><dl><dt>Catégorie</dt>'
        "<dd>Appel international</dd></dl></div>"
        '<ul class="links"><li class="node-readmore">'
        '<a href="/fr/financements/appel-avec-webinaire">En savoir plus</a></li></ul>'
        "</div></div></body></html>"
    )
    candidates = FrsFnrsBelgiumConnector().parse_html(html, BASE[FNRS_KEY])
    assert len(candidates) == 1
    assert candidates[0].close_date is None
    assert "close-date-unknown" in candidates[0].topics


def test_frs_fnrs_family_hubs_are_not_call_sheets() -> None:
    from app.connectors.frs_fnrs import is_detail_url

    assert is_detail_url("https://www.frs-fnrs.be/fr/financements/water4all-appel") is True
    assert is_detail_url("https://www.frs-fnrs.be/fr/financements/chercheur-doctorant") is False
    assert is_detail_url("https://www.frs-fnrs.be/fr/financements") is False


# ── Research Ireland ──────────────────────────────────────────────────────


def test_research_ireland_parse_reads_the_open_panel() -> None:
    candidates = ResearchIrelandConnector().parse_html(
        fixture("research_ireland_funding.html"), BASE[RI_KEY]
    )
    assert len(candidates) == 2
    rch = next(c for c in candidates if c.title == "Resilient Cultural Heritage Partnership")
    assert rch.close_date is not None and rch.close_date.date() == date(2027, 1, 11)
    assert rch.official_url == "https://www.researchireland.ie/funding/resilient-cultural-heritage/"
    cyber = next(c for c in candidates if c.title == "Cyber Security Innovation Challenge")
    assert cyber.close_date is not None and cyber.close_date.date() == date(2027, 1, 19)


def test_research_ireland_ordinals_are_normalized() -> None:
    segment = ri_deadline_segment("Deadline: 11th January 2027, 13:00 (Irish local time)")
    assert "11th" not in segment
    assert segment.startswith("Deadline:")


def test_research_ireland_card_without_deadline_is_marked() -> None:
    html = (
        '<html><body><div id="tabpanel-open">'
        '<div class="w-full px-4 mb-10"><div class="relative w-full">'
        '<span class="status">Open</span><h3>Programme without a deadline</h3>'
        '<a class="btn" href="/funding/programme-without-deadline/">Learn more</a>'
        "</div></div></div></body></html>"
    )
    candidates = ResearchIrelandConnector().parse_html(html, BASE[RI_KEY])
    assert len(candidates) == 1
    assert candidates[0].close_date is None
    assert "close-date-unknown" in candidates[0].topics


def test_research_ireland_webinar_date_is_not_the_deadline() -> None:
    """Sólo el bloque `Deadline` decide el cierre; otra fecha del card no."""
    html = (
        '<html><body><div id="tabpanel-open">'
        '<div class="w-full px-4 mb-10"><div class="relative w-full">'
        '<span class="status">Open</span><h3>Programme with a webinar</h3>'
        '<a class="btn" href="/funding/programme-with-a-webinar/">Learn more</a>'
        "<div>Programme Type</div><div>Information webinar: 3 December 2026</div>"
        "</div></div></div></body></html>"
    )
    candidates = ResearchIrelandConnector().parse_html(html, BASE[RI_KEY])
    assert len(candidates) == 1
    assert candidates[0].close_date is None
    assert "close-date-unknown" in candidates[0].topics


# ── NRF Kenya ─────────────────────────────────────────────────────────────


def test_nrf_parse_reads_the_feed_deadline() -> None:
    candidates = NrfKenyaConnector().parse_feed(fixture("nrf_kenya_grants_feed.xml"), BASE[NRF_KEY])
    by_id = {candidate.external_id: candidate for candidate in candidates}
    assert len(candidates) == 3
    postgrad = by_id["postgraduate-research-grants-nrf001-2026"]
    assert postgrad.close_date is not None and postgrad.close_date.date() == date(2026, 3, 6)
    # La fecha de publicación (pubDate) nunca se usa como apertura ni cierre.
    assert postgrad.open_date is None
    pamoja = by_id["kenya-france-pamoja-phc-2026"]
    assert pamoja.close_date is not None and pamoja.close_date.date() == date(2025, 9, 15)


def test_nrf_weekday_and_ordinal_are_normalized() -> None:
    segment = nrf_deadline_segment("Deadline: Friday, 6th March 2026. Webinar follows")
    assert "Friday" not in segment
    assert "6th" not in segment
    assert segment.startswith("Deadline:")


def test_nrf_entry_without_deadline_label_is_marked() -> None:
    feed = (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0">'
        "<channel><title>Grants</title><item>"
        "<title>Announcement without a deadline</title>"
        "<link>https://www.nrf.go.ke/announcement-without-a-deadline/</link>"
        "<pubDate>Tue, 22 Jul 2025 10:09:59 +0000</pubDate>"
        "<description><![CDATA[<p>Save the date for our annual forum.</p>]]></description>"
        "</item></channel></rss>"
    )
    candidates = NrfKenyaConnector().parse_feed(feed, BASE[NRF_KEY])
    assert len(candidates) == 1
    assert candidates[0].close_date is None
    assert "close-date-unknown" in candidates[0].topics


def test_nrf_webinar_date_is_not_the_deadline() -> None:
    """Una fecha del cuerpo sin etiqueta de plazo no se convierte en cierre."""
    feed = (
        '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0">'
        "<channel><title>Grants</title><item>"
        "<title>Announcement with a webinar</title>"
        "<link>https://www.nrf.go.ke/announcement-with-a-webinar/</link>"
        "<description><![CDATA[<p>Join our information webinar on 3 December 2026.</p>"
        "<p>Venue details to follow.</p>]]></description>"
        "</item></channel></rss>"
    )
    candidates = NrfKenyaConnector().parse_feed(feed, BASE[NRF_KEY])
    assert len(candidates) == 1
    assert candidates[0].close_date is None
    assert "close-date-unknown" in candidates[0].topics


def test_nrf_wordpress_routes_are_not_announcements() -> None:
    from app.connectors.nrf_kenya import is_detail_url

    assert is_detail_url("https://www.nrf.go.ke/call-for-research-proposals/") is True
    assert is_detail_url("https://www.nrf.go.ke/category/grants-and-calls/") is False
    assert is_detail_url("https://www.nrf.go.ke/events/") is False


# ── SSHRC ─────────────────────────────────────────────────────────────────


def test_sshrc_parse_picks_the_next_competition() -> None:
    candidates = SshrcCanadaConnector().parse_payload(
        fixture("sshrc_opportunities.js"), BASE[SSHRC_KEY], now=NOW
    )
    by_id = {candidate.external_id: candidate for candidate in candidates}
    assert len(candidates) == 3
    # Aid to Scholarly Journals sólo tiene concursos 2021/2025: ya cerraron.
    assert not any("aid-scholarly" in str(key) for key in by_id)
    connection = by_id["connection-grants-2027-competition"]
    assert connection.close_date is not None and connection.close_date.date() == date(2027, 2, 1)
    # Del concurso 2026-11-02 (pasado) se salta al 2027-02-01.
    assert "Next competition: February 2027 Competition" in connection.summary


def test_sshrc_undated_competition_is_marked() -> None:
    """El concurso 2027 de Partnership Engage sólo publica launchDate."""
    payload = (
        "export default {opportunities: [{"
        'title: {en: "Partnership Engage Grants"},'
        'link: {en: "/en/funding/opportunities/partnership-engage-grants.aspx"},'
        'competitions: [{year: 2027, title: {en: "2027 Competitions"},'
        'launchDate: {en: "December 2026"}}]}]};'
    )
    candidates = SshrcCanadaConnector().parse_payload(payload, BASE[SSHRC_KEY], now=NOW)
    assert len(candidates) == 1
    assert candidates[0].close_date is None
    assert "close-date-unknown" in candidates[0].topics


def test_sshrc_launch_date_is_never_the_close() -> None:
    """El `launchDate` del concurso se documenta, jamás se toma como cierre."""
    payload = (
        "export default {opportunities: [{"
        'title: {en: "Rounds with a launch date"},'
        'link: {en: "/en/funding/opportunities/rounds-with-a-launch-date.aspx"},'
        'competitions: [{year: 2027, title: {en: "2027 Competitions"},'
        'launchDate: {en: "1 December 2026"}}]}]};'
    )
    candidates = SshrcCanadaConnector().parse_payload(payload, BASE[SSHRC_KEY], now=NOW)
    assert len(candidates) == 1
    assert "Launch date: 1 December 2026" in candidates[0].summary
    assert candidates[0].close_date is None
    assert "close-date-unknown" in candidates[0].topics


def test_sshrc_module_payload_tolerates_js_syntax() -> None:
    """El archivo real es JS: comentarios, claves sin comillas y comas finales."""
    data = module_payload(fixture("sshrc_opportunities.js"))
    opportunities = data.get("opportunities")
    assert isinstance(opportunities, list)
    assert len(opportunities) == 4
    assert module_payload("<html>blocked</html>") == {}


def test_sshrc_next_competition_skips_closed_rounds() -> None:
    competitions = [
        {"deadline": "2025-09-10T20:00:00"},
        {"deadline": "2027-02-02T20:00:00"},
        {"deadline": "2026-12-15T20:00:00"},
    ]
    chosen, all_closed = next_competition(competitions, NOW)
    assert all_closed is False
    assert chosen is not None and chosen["deadline"] == "2026-12-15T20:00:00"
    assert next_competition([{"deadline": "2025-09-10T20:00:00"}], NOW) == (None, True)


# ── AEI Spain ─────────────────────────────────────────────────────────────


def test_aei_parse_reads_the_application_window() -> None:
    detail_url = DETAIL_SAMPLE[AEI_KEY]
    candidates = AeiSpainConnector().parse_html(
        fixture("aei_buscador_convocatorias.html"),
        BASE[AEI_KEY],
        {detail_url: fixture("aei_convocatoria_detail.html")},
    )
    by_id = {candidate.external_id: candidate for candidate in candidates}
    assert len(candidates) == 3
    cierva = by_id["ayudas-contratos-juan-cierva-2026"]
    assert cierva.open_date is not None and cierva.open_date.date() == date(2026, 11, 12)
    assert cierva.close_date is not None and cierva.close_date.date() == date(2026, 12, 3)
    # Sin ficha descargada no hay ventana: None + marca, nunca la fecha del listado.
    ryc = by_id["ayudas-contratos-ramon-cajal-ryc-2026"]
    assert ryc.close_date is None
    assert "close-date-unknown" in ryc.topics


def test_aei_application_window_uses_min_and_max() -> None:
    open_date, close_date = application_window(fixture("aei_convocatoria_detail.html"))
    assert open_date is not None and close_date is not None
    assert open_date < close_date
    assert application_window("<html><body>Sin plazos</body></html>") == (None, None)


def test_aei_sheet_without_plazos_row_keeps_close_unknown() -> None:
    """La fecha de publicación de la ficha no es el cierre de la convocatoria."""
    detail = (
        '<html lang="es"><body><article><h1>Convocatoria sin plazos</h1>'
        "<table><tbody><tr><th>Fecha de publicación</th>"
        '<td><time datetime="2026-11-10T12:00:00Z">10/11/2026</time></td></tr></tbody></table>'
        "</article></body></html>"
    )
    listing = (
        '<html><body><div class="view-content"><div class="item-list"><ul>'
        '<li><div class="views-field views-field-title">'
        '<a href="/convocatorias/buscador-convocatorias/convocatoria-sin-plazos">'
        "Convocatoria sin plazos publicados</a></div>"
        '<div class="views-field views-field-field-status"><div class="field-content">Abierta</div></div>'
        "</li></ul></div></div></body></html>"
    )
    detail_url = (
        "https://www.aei.gob.es/convocatorias/buscador-convocatorias/convocatoria-sin-plazos"
    )
    candidates = AeiSpainConnector().parse_html(listing, BASE[AEI_KEY], {detail_url: detail})
    assert len(candidates) == 1
    assert candidates[0].close_date is None
    assert "close-date-unknown" in candidates[0].topics


def test_aei_listing_skips_closed_calls() -> None:
    html = (
        '<html><body><div class="view-content"><div class="item-list"><ul>'
        '<li><div class="views-field views-field-title"><a href="/convocatorias/buscador-convocatorias/cerrada-2025">'
        "Convocatoria cerrada 2025</a></div>"
        '<div class="views-field views-field-field-status"><div class="field-content">Cerrada</div></div></li>'
        "</ul></div></div></body></html>"
    )
    assert AeiSpainConnector().parse_html(html, BASE[AEI_KEY], {}) == []


# ── SAMRC ─────────────────────────────────────────────────────────────────


def test_samrc_parse_reads_the_call_sheet_fields() -> None:
    candidates = SamrcConnector().parse_call_sheets(
        {DETAIL_SAMPLE[SAMRC_KEY]: fixture("samrc_funding_sheet.html")}
    )
    assert len(candidates) == 1
    sheet = candidates[0]
    assert sheet.title == "Self-initiated Research Grants Programme"
    assert sheet.open_date is not None and sheet.open_date.date() == date(2025, 10, 31)
    assert sheet.close_date is not None and sheet.close_date.date() == date(2025, 12, 12)
    assert sheet.external_id == "SAMRC-RFA-SIR-2025"


def test_samrc_rolling_sheet_is_marked() -> None:
    """La convocatoria de conferencias explica la regla de seis meses, sin día."""
    html = (
        '<html><body><article class="node node--type-funding">'
        '<h1 class="post-title"><span>Conference Applications</span></h1>'
        '<div class="portfolio-informations">'
        '<div class="item-information"><span>Call Name </span><span> Conference Applications</span></div>'
        '<div class="item-information"><span>Call Number </span><span> SAMRC-RFA-CONF</span></div>'
        '<div class="item-information"><span>Opening date </span><span> 1 May 2026</span></div>'
        "</div></article></body></html>"
    )
    candidates = SamrcConnector().parse_call_sheets(
        {"https://www.samrc.ac.za/funding/conference-applications": html}
    )
    assert len(candidates) == 1
    assert candidates[0].open_date is not None
    assert candidates[0].open_date.date() == date(2026, 5, 1)
    assert candidates[0].close_date is None
    assert "close-date-unknown" in candidates[0].topics


def test_samrc_hub_page_without_sheet_table_yields_nothing() -> None:
    html = "<html><body><main><h1>Funding</h1><p>Request for Applications</p></main></body></html>"
    candidates = SamrcConnector().parse_call_sheets(
        {"https://www.samrc.ac.za/funding/self-initiated-research": html}
    )
    assert candidates == []


# ── VR Sweden ─────────────────────────────────────────────────────────────


def test_vr_window_dates_are_normalized_from_swedish() -> None:
    open_date, close_date = vr_window_dates("27 oktober - 21 januari 2027")
    assert open_date is not None and open_date.date() == date(2026, 10, 27)
    assert close_date is not None and close_date.date() == date(2027, 1, 21)
    later_open, later_close = vr_window_dates("03 februari - 09 mars 2027")
    assert later_open is not None and later_open.date() == date(2027, 2, 3)
    assert later_close is not None and later_close.date() == date(2027, 3, 9)


def test_vr_single_date_is_not_a_window() -> None:
    """Un extremo suelto no dice si es apertura o cierre: None, no adivinar."""
    assert vr_window_dates("21 januari 2027") == (None, None)
    assert vr_window_dates("") == (None, None)


def test_vr_parse_reads_the_vignette() -> None:
    connector = VrSwedenConnector()
    url = DETAIL_SAMPLE[VR_KEY]
    candidates = connector.parse_pages({url: fixture("vr_sweden_utlysning.html")})
    assert len(candidates) == 1
    assert candidates[0].title.startswith("Projektbidrag")
    assert candidates[0].open_date is not None
    assert candidates[0].open_date.date() == date(2026, 10, 27)
    assert candidates[0].close_date is not None
    assert candidates[0].close_date.date() == date(2027, 1, 21)


def test_vr_closed_sheet_is_dropped() -> None:
    html = (
        "<html><body><h1>Stängd utlysning om något</h1>"
        '<p class="vignette">Stängd utlysning</p>'
        '<p class="vignetteTag"> 06 maj - 03 juni 2026 </p></body></html>'
    )
    candidates = VrSwedenConnector().parse_pages(
        {"https://www.vr.se/soka-finansiering/utlysningar/2026-05-06-stangd.html": html}
    )
    assert candidates == []


def test_vr_sheet_without_vignette_is_marked() -> None:
    """`Bidragsperioden startar` es el inicio del proyecto: no es un cierre."""
    html = (
        "<html><body><h1>Utlysning utan fönster</h1>"
        '<div class="sv-text-portlet-content"><p class="normal">'
        "<strong>Bidragsperioden startar:</strong> Januari 2028</p></div></body></html>"
    )
    candidates = VrSwedenConnector().parse_pages(
        {"https://www.vr.se/soka-finansiering/utlysningar/2026-11-11-utan-fonster.html": html}
    )
    assert len(candidates) == 1
    assert candidates[0].close_date is None
    assert candidates[0].open_date is None
    assert "close-date-unknown" in candidates[0].topics


def test_vr_project_start_is_not_the_close() -> None:
    """`Bidragsperioden startar` / `Bidragsbeslut` are not the application window."""
    html = (
        "<html><body><h1>Utlysning med projektstart</h1>"
        '<div class="sv-text-portlet-content">'
        '<p class="normal"><strong>Bidragsperioden startar:</strong> 1 februari 2027</p>'
        '<p class="normal"><strong>Bidragsbeslut publiceras:</strong> 12 november 2027</p>'
        "</div></body></html>"
    )
    candidates = VrSwedenConnector().parse_pages(
        {"https://www.vr.se/soka-finansiering/utlysningar/2026-11-11-projektstart.html": html}
    )
    assert len(candidates) == 1
    assert candidates[0].close_date is None
    assert candidates[0].open_date is None
    assert "close-date-unknown" in candidates[0].topics


def test_vr_sitemap_selects_recent_calls_only() -> None:
    urls = select_call_urls(fixture("vr_sweden_sitemap.xml"), now=NOW)
    assert len(urls) == 3
    assert all("/soka-finansiering/utlysningar/2026-" in url for url in urls)
    # La ficha histórica de 2023 queda fuera de la ventana de años.
    assert not any("2023-" in url for url in urls)


def test_vr_sitemap_respects_the_page_budget() -> None:
    urls = select_call_urls(fixture("vr_sweden_sitemap.xml"), now=NOW, limit=2)
    assert len(urls) == 2
