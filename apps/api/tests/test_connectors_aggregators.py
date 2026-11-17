"""Conectores del directorio mundial — tanda agregadores/institucionales (S2).

Cobertura de T6 (`grantconnect-au`), T7 (`canada-research-calendar`), T11
(`icetex-snibce`), T12 (`untourism-startups`) y T13 primera mitad
(`terra-viva-grants`, `opportunity-desk`, `fundsforngos`).

Offline total: cada parse corre contra el fixture versionado en
`tests/fixtures/` (markup/JSON/feed reales, sanitizados; ver la cabecera de
cada archivo). Cero red. Cada fuente cubre lo pedido por S2:

  (a) una convocatoria con cierre publicado queda con `close_date` real;
  (b) el ruido (navegacion, paginacion, items no-convocatoria) no produce
      candidatos;
  (c) `official_url` es absoluta y del dominio de la fuente.

Ademas: fecha no reconocida -> `close_date=None` + marca explicita
`close-date-unknown` (nunca una fecha inventada), detector anti-bot
ESTRUCTURAL (marcador de WAF **y** cero enlaces/items, leccion de L4) y el
`enabled` del seed coincide con lo medido en vivo (L9).
"""

from __future__ import annotations

import ast
import json
from datetime import date, datetime
from pathlib import Path

import pytest

from app.connectors.base import OpportunityCandidate, RawSourceResult
from app.connectors.canada import (
    CLOSE_DATE_UNKNOWN_TOPIC as CANADA_UNKNOWN_TOPIC,
)
from app.connectors.canada import (
    SOURCE_KEY as CANADA_KEY,
)
from app.connectors.canada import CanadaResearchCalendarConnector
from app.connectors.canada import is_detail_url as canada_is_detail
from app.connectors.factory import connector_for
from app.connectors.fundsforngos import SOURCE_KEY as FFN_KEY
from app.connectors.fundsforngos import FundsForNgosConnector, is_challenge_page as ffn_challenge
from app.connectors.grantconnect import SOURCE_KEY as GCAU_KEY
from app.connectors.grantconnect import (
    GrantConnectAuConnector,
    is_challenge_page as gca_challenge,
    is_detail_url as gca_is_detail_url,
)
from app.connectors.icetex_snibce import SOURCE_KEY as ICETEX_KEY
from app.connectors.icetex_snibce import IcetexSnibceConnector, is_detail_url as icetex_is_detail
from app.connectors.opportunity_desk import SOURCE_KEY as OD_KEY
from app.connectors.opportunity_desk import OpportunityDeskConnector
from app.connectors.registry import get_connector
from app.connectors.terra_viva import SOURCE_KEY as TV_KEY
from app.connectors.terra_viva import TerraVivaGrantsConnector
from app.connectors.untourism import (
    CLOSE_DATE_UNKNOWN_TOPIC as UNTOURISM_UNKNOWN_TOPIC,
)
from app.connectors.untourism import SOURCE_KEY as UNTOURISM_KEY
from app.connectors.untourism import UntourismStartupsConnector

FIXTURES = Path(__file__).parent / "fixtures"
SEED_PATH = Path(__file__).resolve().parents[1] / "app" / "db" / "seed.py"

CHALLENGE_MARKERS = (
    "just a moment",
    "attention required",
    "cf-browser-verification",
    "challenge-platform",
    "_incapsula_resource",
    "incap_ses_",
    "captcha-delivery",
    "request unsuccessful",
)


def _read(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def _by_url(cands: list[OpportunityCandidate], needle: str) -> OpportunityCandidate:
    for cand in cands:
        if needle in cand.official_url:
            return cand
    raise AssertionError(f"no candidate for {needle}: {[c.official_url for c in cands]}")


def _seed_definitions_by_key() -> dict[str, dict]:
    """Lee `source_definitions` del seed por AST (solo lectura, sin DB)."""
    tree = ast.parse(SEED_PATH.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "seed_default_sources":
            for stmt in node.body:
                if not isinstance(stmt, ast.Assign):
                    continue
                for target in stmt.targets:
                    if isinstance(target, ast.Name) and target.id == "source_definitions":
                        return {item["key"]: item for item in ast.literal_eval(stmt.value)}
    raise AssertionError("source_definitions not found in seed_default_sources")


# ══════════════════════════════════════════════════════════════════════════
# T6 — grantconnect-au (listado HTML servido, HTTP plano)
# ══════════════════════════════════════════════════════════════════════════


@pytest.fixture()
def grantconnect() -> GrantConnectAuConnector:
    return GrantConnectAuConnector()


@pytest.fixture()
def grantconnect_candidates(grantconnect: GrantConnectAuConnector) -> list[OpportunityCandidate]:
    return grantconnect.parse_html(_read("grantconnect_au_go_list.html"), grantconnect.base_url)


def test_grantconnect_keeps_real_close_date(grantconnect_candidates) -> None:
    """ "Close Date & Time: 18-Nov-2026 2:00 pm (ACT Local Time)" -> 2026-11-18."""
    cand = _by_url(grantconnect_candidates, "e06c72b3-e4cc-4c3b-8205-cc8b91b4a515")
    assert (
        cand.title == "Distinguished Fellow for Prevention and Early Intervention in Child Health"
    )
    assert cand.close_date == datetime(2026, 11, 18)
    assert cand.entity == "Department of Health, Disability and Ageing"
    assert cand.country == "Australia"
    assert cand.external_id == "GO8650"


def test_grantconnect_close_date_none_when_listing_publishes_no_date(grantconnect) -> None:
    """Sin fecha reconocible no se inventa: None + marca close-date-unknown."""
    html = """
    <html><body><main>
      <article role="article"><div class="row">
        <div class="col-sm-4"><div class="box"><p class="font20" role="heading"
          aria-level="2">Ongoing grant opportunity</p></div></div>
        <div class="col-sm-8"><div class="box">
          <div class="list-desc"><span>GO ID:</span>
            <div class="list-desc-inner"><a href="/Go/Show?GoUuid=aaaaaaaa-1111">GO9001</a></div></div>
          <div class="list-desc"><span>Close Date &amp; Time:</span>
            <div class="list-desc-inner">Ongoing</div></div>
          <div class="list-desc"><span>Agency:</span>
            <div class="list-desc-inner">Department of Example</div></div>
        </div></div>
      </div></article>
    </main></body></html>
    """
    cands = grantconnect.parse_html(html, grantconnect.base_url)
    assert len(cands) == 1
    assert cands[0].close_date is None
    assert "close-date-unknown" in cands[0].topics
    assert "desconocido" in cands[0].summary.lower()


def test_grantconnect_navigation_noise_is_discarded(grantconnect_candidates) -> None:
    """Menu, paginacion y pie no producen candidatos: solo las 3 tarjetas."""
    assert len(grantconnect_candidates) == 3, [c.official_url for c in grantconnect_candidates]
    for cand in grantconnect_candidates:
        assert "/Go/Show?GoUuid=" in cand.official_url
        assert "/list" not in cand.official_url
        assert "?page=" not in cand.official_url
        assert "help.grants.gov.au" not in cand.official_url
    titles = {cand.title for cand in grantconnect_candidates}
    for noise in ("Grant Documents", "Grant Awards", "Forecast Opportunities", "Register", "Next"):
        assert noise not in titles


def test_grantconnect_official_url_is_absolute(grantconnect_candidates) -> None:
    assert grantconnect_candidates
    for cand in grantconnect_candidates:
        assert cand.official_url.startswith("https://www.grants.gov.au/Go/Show?GoUuid=")
        assert gca_is_detail_url(cand.official_url) is True


def test_grantconnect_challenge_detector_is_structural(grantconnect) -> None:
    """Marcador de WAF + articulos reales != challenge (leccion de L4)."""
    served = _read("grantconnect_au_go_list.html").replace(
        "</head>", '<script src="/_Incapsula_Resource?SWJIYLWA=1"></script></head>', 1
    )
    assert gca_challenge(served) is False
    assert len(grantconnect.parse_html(served, grantconnect.base_url)) == 3

    shell = '<html><head><title>Just a moment...</title><script src="/cdn-cgi/challenge-platform/x.js"></script></head><body></body></html>'
    assert gca_challenge(shell) is True
    assert grantconnect.parse_html(shell, grantconnect.base_url) == []


def test_grantconnect_is_registered_and_validates(grantconnect) -> None:
    assert isinstance(get_connector(GCAU_KEY), GrantConnectAuConnector)
    assert isinstance(connector_for(GCAU_KEY), GrantConnectAuConnector)

    ok = OpportunityCandidate(
        title="Distinguished Fellow",
        entity="Department of Health, Disability and Ageing",
        country="Australia",
        official_url="https://www.grants.gov.au/Go/Show?GoUuid=e06c72b3-e4cc-4c3b-8205-cc8b91b4a515",
    )
    off_domain = OpportunityCandidate(
        title="Otra cosa",
        entity="X",
        country="Australia",
        official_url="https://example.com/Go/Show?GoUuid=e06c72b3",
    )
    listing = OpportunityCandidate(
        title="Current Grant Opportunity List",
        entity="X",
        country="Australia",
        official_url="https://www.grants.gov.au/Go/List",
    )

    import asyncio

    assert asyncio.run(grantconnect.validate(ok)).ok is True
    assert asyncio.run(grantconnect.validate(off_domain)).ok is False
    assert asyncio.run(grantconnect.validate(listing)).ok is False


# ══════════════════════════════════════════════════════════════════════════
# T7 — canada-research-calendar (tabla HTML; render-first)
# ══════════════════════════════════════════════════════════════════════════


@pytest.fixture()
def canada() -> CanadaResearchCalendarConnector:
    return CanadaResearchCalendarConnector()


@pytest.fixture()
def canada_candidates(canada: CanadaResearchCalendarConnector) -> list[OpportunityCandidate]:
    return canada.parse_html(_read("canada_research_calendar.html"), canada.base_url)


def test_canada_keeps_iso_and_abbreviated_dates(canada_candidates) -> None:
    """ISO (2026-11-24) y DD-Mon-YY (03-Dec-26) se parsean al mismo close_date."""
    team_grant = _by_url(canada_candidates, "vwOpprtntyDtls.do?prog=4393")
    assert team_grant.title == "Team Grant : Health Effects of Ultra-Processed Foods"
    assert team_grant.close_date == datetime(2026, 11, 24)
    assert team_grant.country == "Canada"
    assert team_grant.entity == "CIHR"

    synthesis = _by_url(canada_candidates, "knowledge-synthesis-grants")
    assert synthesis.close_date == datetime(2026, 12, 3)

    mcdonald = _by_url(canada_candidates, "arthur-b-mcdonald-fellowships")
    assert mcdonald.close_date == datetime(2026, 12, 14)


def test_canada_undated_rows_are_marked_not_invented(canada_candidates) -> None:
    """ "No deadline" / "Open" / "Varies by institution" -> None + marca."""
    for needle in (
        "applied-research-and-development-grants",
        "undergraduate-student-research-awards",
    ):
        cand = _by_url(canada_candidates, needle)
        assert cand.close_date is None, cand.title
        assert CANADA_UNKNOWN_TOPIC in cand.topics
        assert "desconocido" in cand.summary.lower()


def test_canada_rows_without_program_link_are_skipped(canada) -> None:
    """La fila sin enlace de programa (solo texto) no produce candidato."""
    html = _read("canada_research_calendar.html")
    cands = canada.parse_html(html, canada.base_url)
    titles = {cand.title for cand in cands}
    assert "NSERC-FRQ NOVA program for junior researchers" not in titles
    # 13 filas en el fixture, 1 sin enlace -> 12 candidatos
    assert len(cands) == 12, [c.title for c in cands]


def test_canada_noise_outside_the_table_is_discarded(canada_candidates) -> None:
    """Filtros/pagina no producen candidatos y las URLs son absolutas."""
    assert canada_candidates
    for cand in canada_candidates:
        assert cand.official_url.startswith("https://")
        assert canada_is_detail(cand.official_url) is True
    titles = {cand.title for cand in canada_candidates}
    for noise in ("All agencies", "CIHR", "NSERC", "Filter", "Reset to defaults"):
        assert noise not in titles


def test_canada_is_registered_and_rejects_foreign_urls(canada) -> None:
    assert isinstance(get_connector(CANADA_KEY), CanadaResearchCalendarConnector)
    assert isinstance(connector_for(CANADA_KEY), CanadaResearchCalendarConnector)
    assert canada_is_detail(canada.base_url) is False

    import asyncio

    foreign = OpportunityCandidate(
        title="Grant elsewhere",
        entity="CIHR",
        country="Canada",
        official_url="https://example.com/funding-opportunity/x",
    )
    assert asyncio.run(canada.validate(foreign)).ok is False
    good = OpportunityCandidate(
        title="Team Grant",
        entity="CIHR",
        country="Canada",
        official_url="https://nserc-crsng.canada.ca/en/funding-opportunity/example",
    )
    assert asyncio.run(canada.validate(good)).ok is True


# ══════════════════════════════════════════════════════════════════════════
# T11 — icetex-snibce (API JSON del SPA)
# ══════════════════════════════════════════════════════════════════════════


@pytest.fixture()
def icetex() -> IcetexSnibceConnector:
    return IcetexSnibceConnector()


@pytest.fixture()
def icetex_candidates(icetex: IcetexSnibceConnector) -> list[OpportunityCandidate]:
    return icetex.parse_json(_read("icetex_snibce_offers.json"), icetex.base_url)


def test_icetex_keeps_real_close_date(icetex_candidates) -> None:
    """`offer_validity_until` es el cierre real de la oferta."""
    cand = _by_url(icetex_candidates, "offer=155")
    assert cand.title == "Gente Milagro 30%"
    assert cand.close_date == datetime(2026, 11, 20)
    assert cand.open_date == datetime(2026, 11, 5)
    assert cand.country == "Colombia"
    assert cand.entity == "Cualquier Universidad de Colombia"
    assert cand.external_id == "155"


def test_icetex_official_url_is_absolute_and_on_domain(icetex_candidates) -> None:
    assert len(icetex_candidates) == 3
    for cand in icetex_candidates:
        assert cand.official_url.startswith("https://snibce.icetex.gov.co/offers.html?offer=")
        assert icetex_is_detail(cand.official_url) is True


def test_icetex_noise_and_malformed_items_are_discarded(icetex) -> None:
    """Items sin id/nombre, y respuestas que no son JSON, no generan basura."""
    payload = json.loads(_read("icetex_snibce_offers.json"))
    data = payload["data"]
    data.append({"id_offers": None, "offer_name": None, "offer_validity_until": "2027-01-01"})
    data.append({"id_offers": 999, "offer_name": "", "offer_validity_until": "2027-01-01"})
    cands = icetex.parse_json(json.dumps(payload), icetex.base_url)
    assert len(cands) == 3
    assert all(c.external_id in {"143", "155", "163"} for c in cands)

    assert icetex.parse_json("<html><body>Just a moment...</body></html>", icetex.base_url) == []


def test_icetex_close_date_none_when_offer_publishes_no_validity(icetex) -> None:
    payload = {
        "data": [
            {
                "id_offers": 4242,
                "offer_name": "Beca sin fecha de vigencia publicada",
                "offer_validity_until": None,
                "publication_date": "2026-11-10",
                "institution": {"educational_institution": "Universidad Ejemplo"},
                "website_url": "https://example.edu/beca",
            }
        ]
    }
    cands = icetex.parse_json(json.dumps(payload), icetex.base_url)
    assert len(cands) == 1
    assert cands[0].close_date is None
    assert "close-date-unknown" in cands[0].topics
    assert "desconocido" in cands[0].summary.lower()


def test_icetex_is_registered_and_validates(icetex) -> None:
    assert isinstance(get_connector(ICETEX_KEY), IcetexSnibceConnector)
    good = OpportunityCandidate(
        title="Gente Milagro 30%",
        entity="Cualquier Universidad de Colombia",
        country="Colombia",
        official_url="https://snibce.icetex.gov.co/offers.html?offer=155",
    )
    bad = OpportunityCandidate(
        title="Otra",
        entity="X",
        country="Colombia",
        official_url="https://example.com/offers.html?offer=155",
    )
    import asyncio

    assert asyncio.run(icetex.validate(good)).ok is True
    assert asyncio.run(icetex.validate(bad)).ok is False


# ══════════════════════════════════════════════════════════════════════════
# T12 — untourism-startups (listado HTML Drupal)
# ══════════════════════════════════════════════════════════════════════════


@pytest.fixture()
def untourism() -> UntourismStartupsConnector:
    return UntourismStartupsConnector()


@pytest.fixture()
def untourism_candidates(untourism: UntourismStartupsConnector) -> list[OpportunityCandidate]:
    return untourism.parse_html(_read("untourism_startups_listing.html"), untourism.base_url)


def test_untourism_parses_current_year_block(untourism_candidates) -> None:
    """El bloque del año más nuevo es el vigente; el archivo historico no entra."""
    titles = [cand.title for cand in untourism_candidates]
    assert len(titles) == 5, titles
    assert "Ukrainian Chapter" in titles
    assert "European Wine Tourism Innovation Challenge" in titles
    assert "UN Tourism Discover Lithuania Challenge" in titles
    assert "Reto de innovación social de ONU Turismo" not in titles


def test_untourism_official_url_is_absolute(untourism_candidates) -> None:
    assert untourism_candidates
    for cand in untourism_candidates:
        assert cand.official_url.startswith("https://www.untourism.int/")
        assert "/es/node/" in cand.official_url or (
            "/es/onu-turismo-competiciones-startup/" in cand.official_url
        )
    morocco = _by_url(untourism_candidates, "concurso-nacional-de-startups-en-marruecos")
    assert morocco.official_url == (
        "https://www.untourism.int/es/onu-turismo-competiciones-startup/"
        "concurso-nacional-de-startups-en-marruecos-organizado-por-onu-turismo-"
        "desafio-de-innovacion-en-turismo-rural-y-comunitario"
    )


def test_untourism_close_date_is_none_and_marked(untourism_candidates) -> None:
    """El listado no publica cierres: None + marca, nunca una fecha inventada."""
    for cand in untourism_candidates:
        assert cand.close_date is None
        assert UNTOURISM_UNKNOWN_TOPIC in cand.topics
        assert "desconocido" in cand.summary.lower()


def test_untourism_navigation_noise_is_discarded(untourism_candidates) -> None:
    titles = {cand.title for cand in untourism_candidates}
    for noise in (
        "Quienes somos",
        "Turismo y Agenda 2030",
        "Contact us",
        "Iniciar sesion",
        "World Tourism Day",
        "Procurement",
        "More info",
        "Saber más",
    ):
        assert noise not in titles
    urls = {cand.official_url for cand in untourism_candidates}
    for noise_url in (
        "/es/quienes-somos",
        "/es/user/login",
        "/es/world-tourism-day",
        "/es/procurement",
        "/es/contact-us",
    ):
        assert not any(noise_url in url for url in urls)


def test_untourism_is_registered_and_validates(untourism) -> None:
    assert isinstance(get_connector(UNTOURISM_KEY), UntourismStartupsConnector)
    good = OpportunityCandidate(
        title="Ukrainian Chapter",
        entity="ONU Turismo",
        country="International",
        official_url="https://www.untourism.int/es/node/17119",
    )
    bad = OpportunityCandidate(
        title="Otra",
        entity="X",
        country="International",
        official_url="https://example.com/es/node/17119",
    )
    import asyncio

    assert asyncio.run(untourism.validate(good)).ok is True
    assert asyncio.run(untourism.validate(bad)).ok is False


# ══════════════════════════════════════════════════════════════════════════
# T13 (1/2) — terra-viva-grants, opportunity-desk, fundsforngos (feeds WP)
# ══════════════════════════════════════════════════════════════════════════


@pytest.mark.asyncio
async def test_terra_viva_close_date_from_content_encoded() -> None:
    """El cierre vive en `content:encoded` ("deadline is 15 November 2026")."""
    connector = TerraVivaGrantsConnector()
    raw = RawSourceResult(
        source_key=TV_KEY,
        url="https://www.terravivagrants.org/feed/",
        content=_read("terra_viva_feed.xml"),
        content_type="application/rss+xml",
    )
    cands = await connector.parse(raw)
    assert len(cands) == 5
    giz = _by_url(cands, "livestock-investment-readiness-program")
    assert giz.title.startswith("GIZ SAIS Accelerator")
    assert giz.close_date == datetime(2026, 11, 15)
    assert giz.open_date is not None and giz.open_date.date() == date(2026, 11, 12)
    for cand in cands:
        assert cand.official_url.startswith("https://www.terravivagrants.org/")
        assert cand.close_date is not None


@pytest.mark.asyncio
async def test_opportunity_desk_close_date_from_description() -> None:
    connector = OpportunityDeskConnector()
    raw = RawSourceResult(
        source_key=OD_KEY,
        url="https://opportunitydesk.org/feed/",
        content=_read("opportunity_desk_feed.xml"),
        content_type="application/rss+xml",
    )
    cands = await connector.parse(raw)
    assert len(cands) == 5
    ejn = _by_url(cands, "ejn-methane-reporting-workshop-2027-in-jakarta-indonesia")
    assert ejn.close_date == datetime(2026, 12, 17)
    assert ejn.open_date is not None and ejn.open_date.date() == date(2026, 11, 17)
    for cand in cands:
        assert cand.official_url.startswith("https://opportunitydesk.org/")


@pytest.mark.asyncio
async def test_fundsforngos_drops_editorial_sample_proposals() -> None:
    """9 de 25 items del feed son "A Sample Grant Proposal": ruido, no convocatoria."""
    connector = FundsForNgosConnector()
    raw = RawSourceResult(
        source_key=FFN_KEY,
        url="https://www.fundsforngos.org/feed/",
        content=_read("fundsforngos_feed.xml"),
        content_type="application/rss+xml",
    )
    cands = await connector.parse(raw)
    assert len(cands) == 5, [c.title for c in cands]
    for cand in cands:
        assert "sample grant proposal" not in cand.title.lower()
        assert "/all-proposals/" not in cand.official_url
    ukraine = _by_url(cands, "submit-applications-for-ukraine-agricultural-support-program")
    assert ukraine.close_date == datetime(2027, 10, 31)
    adg = _by_url(cands, "adg-community-grants-program")
    assert adg.close_date == datetime(2026, 12, 17)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("connector_cls", "fixture_name"),
    [
        (TerraVivaGrantsConnector, "fundsforngos_cloudflare_challenge.html"),
        (OpportunityDeskConnector, "fundsforngos_cloudflare_challenge.html"),
        (FundsForNgosConnector, "fundsforngos_cloudflare_challenge.html"),
    ],
)
async def test_feed_connectors_discard_waf_challenge(connector_cls, fixture_name) -> None:
    """Cloudflare sirve su challenge en lugar del feed: 0 candidatos, nunca basura."""
    connector = connector_cls()
    assert ffn_challenge(_read(fixture_name)) is True
    raw = RawSourceResult(
        source_key=connector.source_key,
        url=connector.base_url,
        content=_read(fixture_name),
        content_type="text/html",
    )
    assert await connector.parse(raw) == []


def test_feed_connectors_are_registered() -> None:
    assert isinstance(get_connector(TV_KEY), TerraVivaGrantsConnector)
    assert isinstance(get_connector(OD_KEY), OpportunityDeskConnector)
    assert isinstance(get_connector(FFN_KEY), FundsForNgosConnector)
    assert isinstance(connector_for("terra-viva-grants"), TerraVivaGrantsConnector)
    assert isinstance(connector_for("opportunity-desk"), OpportunityDeskConnector)
    assert isinstance(connector_for("fundsforngos"), FundsForNgosConnector)


# ══════════════════════════════════════════════════════════════════════════
# Seed + preservacion del dispatch existente
# ══════════════════════════════════════════════════════════════════════════

EXPECTED_SEED = {
    "grantconnect-au": {"enabled": True, "hosts": {"grants.gov.au", "www.grants.gov.au"}},
    "canada-research-calendar": {
        "enabled": True,
        "hosts": {"canada.ca", "www.canada.ca", "nserc-crsng.canada.ca"},
    },
    # Deshabilitada: robots.txt del SNS delega /api/ y los datos viven en
    # /SNIBCE_API/api/... (ver cabecera del conector y el seed).
    "icetex-snibce": {"enabled": False, "hosts": {"snibce.icetex.gov.co"}},
    "untourism-startups": {"enabled": True, "hosts": {"untourism.int", "www.untourism.int"}},
    "terra-viva-grants": {
        "enabled": True,
        "hosts": {"terravivagrants.org", "www.terravivagrants.org"},
    },
    "opportunity-desk": {"enabled": True, "hosts": {"opportunitydesk.org"}},
    "fundsforngos": {"enabled": True, "hosts": {"fundsforngos.org", "www.fundsforngos.org"}},
}


def test_seed_has_the_seven_sources_with_measured_enabled_flag() -> None:
    defs = _seed_definitions_by_key()
    for key, expected in EXPECTED_SEED.items():
        assert key in defs, f"{key} missing from seed"
        definition = defs[key]
        assert definition.get("enabled", True) is expected["enabled"], key
        assert definition["scraping_frequency"] == "daily", key
        assert definition["source_type"] in {"html", "api", "rss"}, key
        assert expected["hosts"].issubset(set(definition["allowed_domains"])), key
        assert definition["base_url"].startswith("https://"), key


def test_seed_keys_are_unique_after_adding_the_seven_sources() -> None:
    tree = ast.parse(SEED_PATH.read_text(encoding="utf-8"))
    keys: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "seed_default_sources":
            for stmt in node.body:
                if isinstance(stmt, ast.Assign):
                    for target in stmt.targets:
                        if isinstance(target, ast.Name) and target.id == "source_definitions":
                            keys = [item["key"] for item in ast.literal_eval(stmt.value)]
    assert len(keys) == len(set(keys))


# PRESERVE: el dispatch por registry de las fuentes de la tanda anterior sigue
# resolviendo igual tras registrar los siete conectores nuevos.
def test_existing_registered_sources_still_resolve() -> None:
    from app.connectors.caf import CafConvocatoriasConnector
    from app.connectors.ted import TedSearchConnector
    from app.connectors.ungm import UngmNoticesConnector

    assert isinstance(connector_for("caf-convocatorias"), CafConvocatoriasConnector)
    assert isinstance(connector_for("ungm-notices"), UngmNoticesConnector)
    assert isinstance(connector_for("ted-search"), TedSearchConnector)
