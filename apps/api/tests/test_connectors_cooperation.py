"""Tests de los conectores del grupo F, primer lote (cooperación y filantropía, S2).

Cobertura por fuente integrada: registro y catálogo, `allowed_domains` sin hosts
de terceros, origen del transporte (bloque Drupal de Gavi, tarjetas Webflow de
Elrha, listado Divi Machine de TrustAfrica y annuaire Joomla + template de JCH
Optimize en la Fondation de France), parse offline contra el fixture versionado
y la regla que costó caro en los lotes anteriores: la fecha autoritativa se
**restaura después** de `thin_fill_candidates`, así que la fecha de publicación,
la de apertura, la del webinar o cualquier otra fecha del texto nunca se
promueve a cierre. Sin día de cierre publicado: `close_date=None` + marca
`close-date-unknown`.

Las cinco fuentes de este lote que **no** se integran tienen su propio test de
ausencia con el motivo verificado en vivo (2026-11-18): NIHR detrás del WAF de
AWS, Robert Carr Fund sin listado de convocatorias, AmplifyChange sin ventana
fechada, AWDF con el llamado cerrado en 2025 y Botnar sin propuestas
espontáneas.

Cero red: cada `parse` corre contra un fixture derivado del payload real (ver
la cabecera de cada fixture para su procedencia).
"""

from __future__ import annotations

import ast
from datetime import date
from pathlib import Path

import pytest

from app.connectors.base import OpportunityCandidate
from app.connectors.elrha import SOURCE_KEY as ELRHA_KEY
from app.connectors.elrha import ElrhaFundingConnector, is_call_url as elrha_is_call_url
from app.connectors.fondation_de_france import SOURCE_KEY as FDF_KEY
from app.connectors.fondation_de_france import (
    FondationDeFranceConnector,
    is_call_url as fdf_is_call_url,
    parse_french_date,
    unwrap_templates,
)
from app.connectors.gavi import SOURCE_KEY as GAVI_KEY
from app.connectors.gavi import (
    GaviCsoFundingConnector,
    clean_call_title,
    is_detail_url as gavi_is_detail_url,
    parse_labelled_date as gavi_parse_date,
)
from app.connectors.registry import get_connector, registered_keys
from app.connectors.trustafrica import SOURCE_KEY as TA_KEY
from app.connectors.trustafrica import TrustAfricaCallsConnector, is_call_url as ta_is_call_url

FIXTURES = Path(__file__).parent / "fixtures"
SEED_PATH = Path(__file__).parents[1] / "app" / "db" / "seed.py"

BASE = {
    GAVI_KEY: (
        "https://www.gavi.org/our-work/funding-civil-society-organisations/application-guidance"
    ),
    ELRHA_KEY: "https://www.elrha.org/funding-opportunities",
    TA_KEY: "https://trustafrica.org/proposals/",
    FDF_KEY: "https://www.fondationdefrance.org/fr/appels-a-projets",
}

CONNECTOR_CLASSES = {
    GAVI_KEY: GaviCsoFundingConnector,
    ELRHA_KEY: ElrhaFundingConnector,
    TA_KEY: TrustAfricaCallsConnector,
    FDF_KEY: FondationDeFranceConnector,
}

# Fichas de detalle usadas por cada parse (clave = official_url exacta).
TA_BASE = "https://trustafrica.org/proposals/"
ELRHA_EOI = (
    "https://www.elrha.org/funding-opportunities/"
    "expression-of-interest-humanitarian-health-and-climate-collaborative-ethiopia-anchor-institution"
)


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
    root = host.removeprefix("www.")
    for domain in domains:
        assert isinstance(domain, str)
        normalized = domain.removeprefix("www.")
        assert (
            normalized == root or root.endswith("." + normalized) or normalized.endswith("." + root)
        ), (domain, host)


@pytest.mark.parametrize("source_key", sorted(CONNECTOR_CLASSES))
def test_verified_sources_are_enabled(source_key: str) -> None:
    """Las cuatro fuentes se verificaron en vivo el 2026-11-18."""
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
    for key in ("icgeb", "canada-research-calendar", "ungm-notices", "caf-convocatorias"):
        entry = entries[key]
        connector = connector_for(key, str(entry["base_url"]), str(entry["source_type"]))
        assert connector.source_key == key


def test_sources_without_a_real_listing_have_neither_connector_nor_seed() -> None:
    """Las cinco fuentes medidas sin convocatorias automatizables no se integran.

    - `nihr-uk`: `https://www.nihr.ac.uk/robots.txt` y `/funding-opportunities`
      responden **405** con "Human Verification" del WAF de AWS en dos
      mediciones; no hay HTML que parsear, así que no hay fixture posible.
    - `robert-carr-fund`: `/funding/` describe el modelo de financiación y el
      sitemap no publica ninguna convocatoria; su REST API responde 401
      (`itsec_rest_api_access_restricted`).
    - `amplify-change`: los cuatro tipos de subvención dicen "Grant opens in
      2027/2028" — ventanas sin fecha, sin cierre publicado.
    - `awdf`: la única página de convocatorias titula "Call for Proposals
      CLOSED" y declara el cierre del ciclo en 2025.
    - `fondation-botnar`: declara "We do not accept unsolicited funding
      proposals" y no publica llamados abiertos.
    """
    entries = seed_entries()
    keys = set(registered_keys())
    for key in (
        "nihr-uk",
        "robert-carr-fund",
        "amplify-change",
        "awdf",
        "fondation-botnar",
    ):
        assert key not in entries, key
        assert key not in keys, key


# ── Gavi ──────────────────────────────────────────────────────────────────


def gavi_candidates() -> list[OpportunityCandidate]:
    return GaviCsoFundingConnector().parse_html(
        fixture("gavi_cso_funding_opportunities.html"), BASE[GAVI_KEY]
    )


def test_gavi_parse_reads_the_latest_grant_opportunities_boxout() -> None:
    candidates = gavi_candidates()
    assert len(candidates) == 1
    call = candidates[0]
    assert call.title == "Call for proposals – Mozambique guidance (July 2026)"
    assert call.open_date is not None and call.open_date.date() == date(2026, 7, 7)
    assert call.close_date is not None and call.close_date.date() == date(2026, 8, 4)
    assert call.official_url == (
        "https://www.gavi.org/news/document-library/call-proposals-mozambique-guidance-july-2026"
    )
    assert call.external_id == "call-proposals-mozambique-guidance-july-2026"


def test_gavi_webinar_date_is_never_the_close() -> None:
    """La línea del webinar (14 julio 2026) se documenta y no decide."""
    call = gavi_candidates()[0]
    assert "14 July 2026" in (call.summary or "") + (call.raw_text or "")
    assert call.close_date is not None and call.close_date.date() != date(2026, 7, 14)
    assert call.close_date.date() == date(2026, 8, 4)


def test_gavi_third_party_links_never_become_the_official_url() -> None:
    """Ni Zoom ni Grantelope: la URL es la guía en gavi.org."""
    for call in gavi_candidates():
        assert call.official_url.startswith("https://www.gavi.org/news/document-library/")
        assert "zoom.us" not in call.official_url
        assert "grantelope" not in call.official_url


def test_gavi_boxout_without_schedule_lines_is_not_a_call() -> None:
    """El boxout informativo (sólo la fecha del briefing) no produce candidato."""
    assert len(gavi_candidates()) == 1


def test_gavi_close_line_takes_the_year_of_the_open_line() -> None:
    assert gavi_parse_date(
        "Applications close Tuesday 4 August, at 17:00", fallback_year=2026
    ) == gavi_parse_date("4 August 2026")
    assert gavi_parse_date("Applications close Tuesday 4 August, at 17:00") is None
    opened = gavi_parse_date("Applications open Tuesday 7 July 2026 at 16:00")
    assert opened is not None and opened.date() == date(2026, 7, 7)


def test_gavi_call_without_a_close_line_is_marked() -> None:
    """Sin 'Applications close' no hay cierre: nunca la fecha de apertura."""
    html = (
        '<html><body><div class="boxout">'
        "<h4>Call for proposals – Kenya guidance (November 2026): "
        '<a href="/news/document-library/call-proposals-kenya-guidance" '
        'title="Call for proposals – Kenya guidance (November 2026)">English</a></h4>'
        "<ul><li>Applications open Monday 2 November 2026 at 09:00 (Nairobi time)</li></ul>"
        "</div></body></html>"
    )
    candidates = GaviCsoFundingConnector().parse_html(html, BASE[GAVI_KEY])
    assert len(candidates) == 1
    assert candidates[0].open_date is not None and candidates[0].open_date.date() == date(
        2026, 11, 2
    )
    assert candidates[0].close_date is None
    assert "close-date-unknown" in candidates[0].topics


def test_gavi_title_cleanup_drops_the_document_decoration() -> None:
    assert (
        clean_call_title(
            "Call for proposals – Mozambique guidance (July 2026) (PDF, 620 KB): "
            "English | Portuguese"
        )
        == "Call for proposals – Mozambique guidance (July 2026)"
    )
    assert clean_call_title("Call for proposals – Nigeria (PDF, 266 KB)") == (
        "Call for proposals – Nigeria"
    )


def test_gavi_detail_url_shape() -> None:
    assert gavi_is_detail_url(
        "https://www.gavi.org/news/document-library/call-proposals-mozambique-guidance-july-2026"
    )
    assert not gavi_is_detail_url(BASE[GAVI_KEY])
    assert not gavi_is_detail_url("https://us06web.zoom.us/meeting/register/abc")
    assert not gavi_is_detail_url("https://gavi.grantelope.com/auth/login/")


# ── Elrha ─────────────────────────────────────────────────────────────────


def elrha_candidates() -> list[OpportunityCandidate]:
    return ElrhaFundingConnector().parse_html(
        fixture("elrha_funding_opportunities.html"),
        BASE[ELRHA_KEY],
        {ELRHA_EOI: fixture("elrha_call_detail_open.html")},
    )


def test_elrha_parse_keeps_open_calls_and_drops_closed_ones() -> None:
    candidates = elrha_candidates()
    assert len(candidates) == 1
    call = candidates[0]
    assert call.official_url == ELRHA_EOI
    assert call.close_date is not None and call.close_date.date() == date(2026, 11, 20)
    assert call.funding_amount_raw == "Up to £2.4 million over five years"
    assert "close-date-unknown" not in call.topics


def test_elrha_closed_ficha_wins_over_an_open_card() -> None:
    """Si la tarjeta no trae la clase `old` pero la ficha se declara cerrada."""
    html = (
        '<html><body><div class="funding-call-card">'
        '<h3 class="funding-call-title">Stale card for a closed call</h3>'
        "<p>A call whose listing card lost the old class.</p>"
        '<a href="/funding-opportunities/r2hc-call-for-research">View call details</a>'
        "</div></body></html>"
    )
    details = {
        "https://www.elrha.org/funding-opportunities/r2hc-call-for-research": fixture(
            "elrha_call_detail_closed.html"
        )
    }
    assert ElrhaFundingConnector().parse_html(html, BASE[ELRHA_KEY], details) == []


def test_elrha_call_without_a_deadline_is_marked() -> None:
    """Sin el par `Application deadline` no se inventa fecha."""
    detail = (
        "<html><body><header><h1>Rolling call</h1>"
        '<div class="closed-call-cta text-weight-semibold w-condition-invisible">'
        "<div>This call is closed</div></div>"
        '<div class="funding-call-key-detail-col">'
        '<div class="single-key-detail"><div class="text-weight-semibold">Funding amount</div>'
        "<div>Up to £50,000</div></div></div></header></body></html>"
    )
    html = (
        '<html><body><div class="funding-call-card">'
        '<h3 class="funding-call-title">Rolling call without a deadline</h3>'
        "<p>Applications are reviewed on a rolling basis.</p>"
        '<a href="/funding-opportunities/rolling-call">View call details</a>'
        "</div></body></html>"
    )
    details = {"https://www.elrha.org/funding-opportunities/rolling-call": detail}
    candidates = ElrhaFundingConnector().parse_html(html, BASE[ELRHA_KEY], details)
    assert len(candidates) == 1
    assert candidates[0].close_date is None
    assert "close-date-unknown" in candidates[0].topics


def test_elrha_call_url_shape() -> None:
    assert elrha_is_call_url(ELRHA_EOI)
    assert not elrha_is_call_url(BASE[ELRHA_KEY])
    assert not elrha_is_call_url("https://www.elrha.org/jobs-and-opportunities")


# ── TrustAfrica ───────────────────────────────────────────────────────────


def trustafrica_candidates() -> list[OpportunityCandidate]:
    details = {
        TA_BASE + "call-for-round-one-applications-2026-west-africa-democracy-fund/": fixture(
            "trustafrica_proposal_detail.html"
        ),
        TA_BASE + "call-for-session-african-philanthropy-conference/": fixture(
            "trustafrica_proposal_detail_abstract.html"
        ),
        TA_BASE + "community-immunity-initiative/": fixture(
            "trustafrica_proposal_detail_no_deadline.html"
        ),
    }
    return TrustAfricaCallsConnector().parse_html(
        fixture("trustafrica_proposals.html"), TA_BASE, details
    )


def test_trustafrica_parse_reads_the_labelled_deadline() -> None:
    by_id = {candidate.external_id: candidate for candidate in trustafrica_candidates()}
    assert len(by_id) == 3
    wadf = by_id["call-for-round-one-applications-2026-west-africa-democracy-fund"]
    assert wadf.close_date is not None and wadf.close_date.date() == date(2026, 4, 30)


def test_trustafrica_publication_date_is_never_the_close() -> None:
    """El byline ("by fatoumata | Apr 7, 2026") se documenta y no decide."""
    by_id = {candidate.external_id: candidate for candidate in trustafrica_candidates()}
    no_deadline = by_id["community-immunity-initiative"]
    assert no_deadline.close_date is None
    assert "close-date-unknown" in no_deadline.topics
    assert "Aug 2, 2021" in (no_deadline.summary or "") + (no_deadline.raw_text or "")


def test_trustafrica_abstract_deadline_is_read_with_its_day_name() -> None:
    by_id = {candidate.external_id: candidate for candidate in trustafrica_candidates()}
    session = by_id["call-for-session-african-philanthropy-conference"]
    assert session.close_date is not None and session.close_date.date() == date(2023, 6, 16)


def test_trustafrica_call_without_a_ficha_is_marked() -> None:
    candidates = TrustAfricaCallsConnector().parse_html(
        fixture("trustafrica_proposals.html"), TA_BASE, {}
    )
    assert len(candidates) == 3
    for candidate in candidates:
        assert candidate.close_date is None
        assert "close-date-unknown" in candidate.topics


def test_trustafrica_call_url_shape() -> None:
    assert ta_is_call_url(
        TA_BASE + "call-for-round-one-applications-2026-west-africa-democracy-fund/"
    )
    assert not ta_is_call_url(TA_BASE)
    assert not ta_is_call_url("https://trustafrica.org/project/african-philanthropy-conference/")


# ── Fondation de France ───────────────────────────────────────────────────


def fdf_candidates() -> list[OpportunityCandidate]:
    return FondationDeFranceConnector().parse_html(
        fixture("fondation_de_france_appels_a_projets.html"), BASE[FDF_KEY]
    )


def test_fdf_parse_unwraps_the_jch_template() -> None:
    """Sin desenvolver el template de JCH Optimize el listado parsea vacío."""
    html = fixture("fondation_de_france_appels_a_projets.html")
    assert len(fdf_candidates()) == 3
    assert '<template class="jchoptimize-reduce-dom__template"' in html
    assert '<template class="jchoptimize-reduce-dom__template"' not in unwrap_templates(html)
    # Desenvolver no es cosmético: el contenido del template no está en el
    # árbol que ve el parser estricto.
    unwrapped_cards = FondationDeFranceConnector().parse_html(html, BASE[FDF_KEY])
    assert {card.external_id for card in unwrapped_cards} == {
        "prevention-violences-jeune-age-adolescent",
        "democratie-sante",
        "etude-interactions-inter-organes",
    }


def test_fdf_labelled_pairs_fill_open_and_close() -> None:
    by_id = {candidate.external_id: candidate for candidate in fdf_candidates()}
    sante = by_id["democratie-sante"]
    assert sante.open_date is not None and sante.open_date.date() == date(2026, 6, 24)
    assert sante.close_date is not None and sante.close_date.date() == date(2026, 9, 10)
    assert sante.language == "fr"
    assert sante.official_url == (
        "https://www.fondationdefrance.org/fr/appels-a-projets/democratie-sante"
    )


def test_fdf_two_deposit_rounds_take_the_last_close() -> None:
    """Dos rondas de depósito: el cierre es la última ventana (24 febrero 2027)."""
    by_id = {candidate.external_id: candidate for candidate in fdf_candidates()}
    violences = by_id["prevention-violences-jeune-age-adolescent"]
    assert violences.close_date is not None and violences.close_date.date() == date(2027, 2, 24)
    assert "16/12/2026" in violences.summary


def test_fdf_opening_date_is_never_the_close() -> None:
    """Sin línea de depósito el cierre queda desconocido, no en la apertura."""
    by_id = {candidate.external_id: candidate for candidate in fdf_candidates()}
    interactions = by_id["etude-interactions-inter-organes"]
    assert interactions.open_date is not None and interactions.open_date.date() == date(2026, 4, 13)
    assert interactions.close_date is None
    assert "close-date-unknown" in interactions.topics


def test_fdf_french_date_is_locale_independent() -> None:
    november = parse_french_date("16 novembre 2026")
    february = parse_french_date("24 février 2027")
    august = parse_french_date("1 août 2026")
    assert november is not None and november.date() == date(2026, 11, 16)
    assert february is not None and february.date() == date(2027, 2, 24)
    assert august is not None and august.date() == date(2026, 8, 1)
    assert parse_french_date("16 juine 2026") is None


def test_fdf_call_url_shape() -> None:
    assert fdf_is_call_url("https://www.fondationdefrance.org/fr/appels-a-projets/democratie-sante")
    assert not fdf_is_call_url(BASE[FDF_KEY])
    assert not fdf_is_call_url("https://www.fondationdefrance.org/fr/appels-a-projets-fa")


# ── validación común ──────────────────────────────────────────────────────


DETAIL_SAMPLE = {
    GAVI_KEY: (
        "https://www.gavi.org/news/document-library/call-proposals-mozambique-guidance-july-2026"
    ),
    ELRHA_KEY: ELRHA_EOI,
    TA_KEY: TA_BASE + "call-for-round-one-applications-2026-west-africa-democracy-fund/",
    FDF_KEY: "https://www.fondationdefrance.org/fr/appels-a-projets/democratie-sante",
}


@pytest.mark.parametrize("source_key", sorted(CONNECTOR_CLASSES))
@pytest.mark.asyncio
async def test_validate_accepts_own_sheet_and_rejects_foreign(source_key: str) -> None:
    connector = CONNECTOR_CLASSES[source_key]()
    good = OpportunityCandidate(
        title="Call for proposals 2027",
        entity="funder",
        country="country",
        official_url=DETAIL_SAMPLE[source_key],
    )
    assert (await connector.validate(good)).ok is True
    foreign = OpportunityCandidate(
        title="Call for proposals 2027",
        entity="funder",
        country="country",
        official_url="https://example.com/funding/opportunity-2027/",
    )
    assert (await connector.validate(foreign)).ok is False
    missing = OpportunityCandidate(
        title="",
        entity="funder",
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
        entity="funder",
        country="country",
        official_url=BASE[source_key],
    )
    assert (await connector.validate(listing)).ok is False
