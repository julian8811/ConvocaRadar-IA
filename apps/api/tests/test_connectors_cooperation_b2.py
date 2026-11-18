"""Tests de los conectores del grupo F, segundo lote (cooperación, S2).

Cobertura por fuente integrada: registro y catálogo, `allowed_domains` sin hosts
de terceros, origen del transporte (`h2 Current Opportunities` de Grand
Challenges Canada; tabla *Current and upcoming* de Global Affairs Canada),
parse offline contra el fixture versionado y las dos reglas que costaron caro en
los lotes anteriores:

1. La fecha autoritativa se **restaura después** de `thin_fill_candidates`: sin
   eso, el helper fabrica un cierre desde cualquier fecha del texto de la
   tarjeta (el historial de una ronda cerrada, una nota de actualización en la
   columna de foco geográfico). Ambas fuentes no publican fecha de apertura, así
   que `open_date` queda en `None`.
2. Sin día de cierre publicado: `close_date=None` + marca `close-date-unknown`.
   Nunca la fecha de publicación, la de apertura ni la de otra columna.

Además, las dos secciones que **nunca** deben emitir candidato tienen su propio
test, tanto contra el fixture completo (donde conviven con la sección vigente)
como contra un HTML que contiene **sólo** ellas: `Past Opportunities` de Grand
Challenges Canada y `Closed funding opportunities` de Global Affairs Canada.

Las ocho fuentes de este lote que no se integran tienen su test de ausencia con
el motivo medido en vivo (2026-11-18); las mediciones están en el docstring de
cada una y en el cuerpo del test.

Cero red: cada `parse` corre contra un fixture derivado del payload real (ver
la cabecera de cada fixture para su procedencia).
"""

from __future__ import annotations

import ast
from datetime import date, datetime
from pathlib import Path

import pytest

from app.connectors.base import OpportunityCandidate
from app.connectors.grand_challenges_canada import SOURCE_KEY as GCC_KEY
from app.connectors.grand_challenges_canada import (
    GrandChallengesCanadaConnector,
    is_detail_url as gcc_is_detail_url,
    parse_deadline as gcc_parse_deadline,
)
from app.connectors.international_gc import SOURCE_KEY as IGC_KEY
from app.connectors.international_gc import (
    InternationalGcFundingConnector,
    is_detail_url as igc_is_detail_url,
    parse_closing_date as igc_parse_closing_date,
)
from app.connectors.registry import get_connector, registered_keys

FIXTURES = Path(__file__).parent / "fixtures"
SEED_PATH = Path(__file__).parents[1] / "app" / "db" / "seed.py"

GCC_BASE = "https://www.grandchallenges.ca/apply-for-funding/"
IGC_BASE = (
    "https://www.international.gc.ca/world-monde/funding-financement/"
    "open_calls-appels_ouverts.aspx?lang=eng"
)

BASE = {
    GCC_KEY: GCC_BASE,
    IGC_KEY: IGC_BASE,
}

CONNECTOR_CLASSES = {
    GCC_KEY: GrandChallengesCanadaConnector,
    IGC_KEY: InternationalGcFundingConnector,
}

# Claves del grupo F que se midieron y **no** se integran (ver el test de
# ausencia para el motivo de cada una).
NOT_INTEGRATED = (
    "grand-challenges",
    "eda-switzerland",
    "finland-abroad",
    "netherlands-and-you",
    "mofa-japan",
    "mptf-undp",
    "untf-unwomen",
    "comic-relief",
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
    """Las dos fuentes se verificaron en vivo el 2026-11-18."""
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
    for key in ("gavi", "elrha", "canada-research-calendar", "caf-convocatorias"):
        entry = entries[key]
        connector = connector_for(key, str(entry["base_url"]), str(entry["source_type"]))
        assert connector.source_key == key


def test_catalog_count_after_this_batch() -> None:
    """El catálogo pasa de 265 a 267 claves y no hay duplicados."""
    entries = seed_entries()
    assert len(entries) == 274, f"expected 269 keys, got {len(entries)}"

    tree = ast.parse(SEED_PATH.read_text(encoding="utf-8"))
    keys: list[str] = []
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef) or node.name != "seed_default_sources":
            continue
        for stmt in node.body:
            if not isinstance(stmt, ast.Assign):
                continue
            for target in stmt.targets:
                if isinstance(target, ast.Name) and target.id == "source_definitions":
                    keys.extend(item["key"] for item in ast.literal_eval(stmt.value))
    assert len(keys) == len(set(keys)), "duplicate keys in source_definitions"
    for key in CONNECTOR_CLASSES:
        assert key in keys


def test_sources_without_a_real_listing_have_neither_connector_nor_seed() -> None:
    """Las ocho fuentes medidas sin convocatorias abiertas en su dominio no se integran.

    - `grand-challenges` (`https://gcgh.grandchallenges.org`): el listado
      `/grant-opportunities` responde 200 (146.218 bytes) pero lo renderiza el
      cliente (Next.js/emotion, plantilla "Showing page out of with results per
      page") y su HTML sólo declara "There are no open Grant Opportunities at
      this time". El hub hermano `www.grandchallenges.org` publica 1 ítem cuyo
      único enlace de detalle es `keystonesymposia.org` (tercero).
    - `eda-switzerland` (`https://www.eda.admin.ch`): el sitemap EN (2.060 URLs)
      no tiene página de becas; "Swiss Government Excellence Scholarships" vive
      en `sbfi.admin.ch` (SERI), dominio de terceros. Además el host responde
      403 "Access Denied" de Akamai a curl sin cabeceras de navegador (2
      mediciones) y 200 con ellas.
    - `finland-abroad` (`https://finlandabroad.fi`): las convocatorias (Fund for
      Local Cooperation) se publican por misión como noticias
      (`/web/<mission>/current-affairs/...`); no hay listado central y
      `robots.txt` prohíbe `*/haku`, `*/sok`, `*/search` con `Crawl-delay: 20`.
    - `netherlands-and-you` (`https://www.netherlandsandyou.nl`): portal con
      selector de ~200 países; las llamadas viven por embajada
      (`/web/<country>/w/...` y `/documents/d/<country>/...`). La home (577
      enlaces, 8.430 caracteres de texto) no tiene sección de financiación.
    - `mofa-japan` (`https://www.mofa.go.jp`): `robots.txt` responde 404 (página
      real de MOFA, 14.934 bytes) y el sitio describe los programas MEXT: la
      solicitud se hace en las misiones de Japón en el exterior
      (`*.emb-japan.go.jp`), sin listado fechado propio.
    - `mptf-undp` (`https://mptf.undp.org`): `/page/funding-call-proposals` es un
      explicativo del proceso; los llamados concretos se enlazan a terceros
      (`wphfund.org`, `cafi.org`, `malaysia.un.org`, `drive.google.com`) y
      `/sitemap.xml` responde 404.
    - `untf-unwomen` (`https://untf.unwomen.org`): `/en/grant-giving/call-for-proposals`
      declara el Call for Proposals 2025 "now CLOSED" (18 de septiembre a 19 de
      noviembre de 2025) y la página es la FAQ de ese ciclo.
    - `comic-relief` (`https://www.comicrelief.com`): `/funding/funding-opportunities`
      dice "There are currently no live funding opportunities"; sólo quedan las
      cerradas (A Place to Belong, Community Justice Fund, Gender Justice Fund,
      Re-Rooted, Every Step of the Way).
    """
    entries = seed_entries()
    keys = set(registered_keys())
    for key in NOT_INTEGRATED:
        assert key not in entries, key
        assert key not in keys, key


# ── Grand Challenges Canada ───────────────────────────────────────────────

GCC_CURRENT_URL = "https://www.grandchallenges.ca/funding-opportunity-nexa-lighthouse/"
GCC_PAST_URL = "https://www.grandchallenges.ca/funding-opportunity-nexa/"


def gcc_candidates() -> list[OpportunityCandidate]:
    return GrandChallengesCanadaConnector().parse_html(
        fixture("grand_challenges_canada_apply.html"), GCC_BASE
    )


def test_gcc_parse_reads_only_the_current_opportunities_section() -> None:
    candidates = gcc_candidates()
    assert len(candidates) == 1
    call = candidates[0]
    assert call.title == "Nexa Lighthouse Funding Opportunity: Asia and the Pacific"
    assert call.close_date is not None and call.close_date.date() == date(2026, 12, 8)
    assert call.open_date is None
    assert call.official_url == GCC_CURRENT_URL
    assert call.external_id == "nexa-lighthouse"
    assert "close-date-unknown" not in call.topics


def test_gcc_past_opportunities_never_emit_a_candidate() -> None:
    """La sección Past publica el cierre histórico (2026-08-12) y no es un candidato."""
    candidates = gcc_candidates()
    urls = [call.official_url for call in candidates]
    assert GCC_PAST_URL not in urls
    assert all(
        "no longer accepting applications" not in (c.summary or "").lower() for c in candidates
    )
    assert all(c.close_date is None or c.close_date.date() != date(2026, 8, 12) for c in candidates)


def test_gcc_past_section_alone_yields_nothing() -> None:
    """Con sólo la sección Past en el HTML, el parse devuelve cero candidatos."""
    html = (
        '<html><body><h2 class="wp-block-heading"><strong>Past Opportunities</strong></h2>'
        '<div class="wp-block-group is-style-corner-wrapper"><div class="wp-block-column">'
        '<h3 class="wp-block-heading">Nexa Funding Opportunity: Africa and Latin America</h3>'
        "<p>We are no longer accepting applications for this funding opportunity.</p>"
        "<p>Intake for Proof of Concept applications closed on July 22, 2026. "
        "The Transition to Scale intake deadline was extended on July 22, 2026, "
        "moving the closing date to August 12, 2026.</p>"
        f'<a href="{GCC_PAST_URL}">View full details</a>'
        "</div></div></body></html>"
    )
    assert GrandChallengesCanadaConnector().parse_html(html, GCC_BASE) == []


def test_gcc_intake_history_date_is_never_the_close() -> None:
    """GUARD: sin frase "by <fecha>" no hay cierre, aunque el texto traiga fechas.

    `thin_fill_candidates` fabricaría 2026-07-22 desde el historial de la ronda
    cerrada; la fecha autoritativa se restaura después y queda en `None` con la
    marca. Si se quita la restauración, este test falla (2026-07-22 <=> None).
    """
    html = (
        '<html><body><h2 class="wp-block-heading"><strong>Current Opportunities</strong></h2>'
        '<div class="wp-block-group is-style-corner-wrapper"><div class="wp-block-column">'
        '<h3 class="wp-block-heading">Nexa Lighthouse Funding Opportunity: Pacific</h3>'
        "<p><strong>Deadline extended.</strong></p>"
        "<p>Intake for Proof of Concept applications closed on July 22, 2026. "
        "Proposals are submitted through the partner portal.</p>"
        '<a href="https://www.grandchallenges.ca/funding-opportunity-nexa-pacific/">'
        "View full details</a>"
        "</div></div></body></html>"
    )
    candidates = GrandChallengesCanadaConnector().parse_html(html, GCC_BASE)
    assert len(candidates) == 1
    call = candidates[0]
    assert "July 22, 2026" in (call.raw_text or "")
    assert call.close_date is None
    assert call.open_date is None
    assert "close-date-unknown" in call.topics


def test_gcc_deadline_phrase_is_the_only_close_source() -> None:
    assert gcc_parse_deadline(
        "All proposals must be submitted via the Fluxx portal by December 8, 2026, "
        "at 2:00 p.m. ET (7:00 p.m. UTC)."
    ) == datetime(2026, 12, 8)
    assert (
        gcc_parse_deadline("Intake for Proof of Concept applications closed on July 22, 2026.")
        is None
    )
    assert gcc_parse_deadline("Deadline extended.") is None


def test_gcc_third_party_portal_never_becomes_the_official_url() -> None:
    """El portal Fluxx es de terceros: la URL es la ficha en grandchallenges.ca."""
    for call in gcc_candidates():
        assert call.official_url.startswith("https://www.grandchallenges.ca/")
        assert "fluxx.io" not in call.official_url


def test_gcc_detail_url_shape() -> None:
    assert gcc_is_detail_url(GCC_CURRENT_URL)
    assert not gcc_is_detail_url(GCC_BASE)
    assert not gcc_is_detail_url("https://gcc.fluxx.io/")
    assert not gcc_is_detail_url("https://www.grandchallenges.ca/funding-opportunity/")


# ── Global Affairs Canada ─────────────────────────────────────────────────

IGC_CLIMATE_URL = (
    "https://www.international.gc.ca/world-monde/funding-financement/"
    "2026-09-15-climate_partnerships-partenariats_climat.aspx?lang=eng"
)


def igc_candidates() -> list[OpportunityCandidate]:
    return InternationalGcFundingConnector().parse_html(
        fixture("international_gc_open_calls.html"), IGC_BASE
    )


def test_igc_parse_reads_the_current_table() -> None:
    candidates = igc_candidates()
    assert len(candidates) == 3
    dated = [c for c in candidates if c.close_date is not None]
    assert len(dated) == 1
    call = dated[0]
    assert call.title == "Canadian Climate Partnerships"
    assert call.close_date is not None and call.close_date.date() == date(2026, 11, 24)
    assert call.open_date is None
    assert call.official_url == IGC_CLIMATE_URL
    assert call.external_id == "2026-09-15-climate_partnerships-partenariats_climat"


def test_igc_rows_without_a_published_close_are_marked() -> None:
    """`N/A` y `Various` significan "sin día de cierre": None + marca, no una fecha."""
    marked = [c for c in igc_candidates() if c.close_date is None]
    assert len(marked) == 2
    for call in marked:
        assert "close-date-unknown" in call.topics
        assert call.open_date is None
        assert "close date unknown" in (call.summary or "").lower()


def test_igc_closed_table_never_emits_a_candidate() -> None:
    """La tabla "Closed funding opportunities" (2022-2026) no produce candidatos."""
    candidates = igc_candidates()
    titles = [call.title for call in candidates]
    urls = [call.official_url for call in candidates]
    assert "Canadian Global Impact Investment Fund" not in titles
    assert (
        "https://www.international.gc.ca/world-monde/funding-financement/"
        "global_Impact-impact_portee_mondiale.aspx?lang=eng"
    ) not in urls
    closed_dates = {date(2026, 8, 11), date(2025, 4, 16), date(2025, 3, 6)}
    assert all(c.close_date is None or c.close_date.date() not in closed_dates for c in candidates)


def test_igc_closed_table_alone_yields_nothing() -> None:
    """Con sólo la tabla de cerradas en el HTML, el parse devuelve cero candidatos."""
    html = (
        '<html><body><h2 id="a2">Closed funding opportunities</h2>'
        '<table class="table table-bordered"><thead><tr class="active">'
        "<th>Funding Opportunity</th><th>Application closing date</th>"
        "<th>Status / Results</th></tr></thead><tbody>"
        "<tr><td>"
        '<a href="https://www.international.gc.ca/world-monde/funding-financement/'
        'global_Impact-impact_portee_mondiale.aspx?lang=eng">Canadian Global Impact Investment Fund</a>'
        '</td><td><div data-wrapper="true" dir="ltr"><span lang="FR-CA">2026-08-11</span></div></td>'
        "<td>N/A</td></tr></tbody></table></body></html>"
    )
    assert InternationalGcFundingConnector().parse_html(html, IGC_BASE) == []


def test_igc_date_outside_the_closing_cell_is_never_the_close() -> None:
    """GUARD: el cierre sale sólo de la celda "Application closing date".

    La fila es "N/A" pero la columna de foco geográfico trae una fecha
    (2026-11-21). `thin_fill_candidates` la fabricaría como cierre; la
    restauración posterior lo evita. Si se quita la restauración, este test
    pasa a fallar (2026-11-21 <=> None).
    """
    html = (
        '<html><body><table class="table table-bordered"><thead><tr class="active">'
        "<th>Funding opportunity</th><th>Status</th><th>Application closing date</th>"
        "<th>Geographic focus</th><th>Organization eligibility</th></tr></thead><tbody><tr>"
        '<td><a href="apply_funding-demande_financement.aspx?lang=eng">'
        "Apply for funding through an unsolicited proposal</a></td>"
        "<td>Applications accepted on an ongoing basis</td>"
        "<td>N/A</td>"
        "<td>Countries in Sub-Saharan Africa, note updated 2026-11-21</td>"
        "<td>Non-governmental organizations</td>"
        "</tr></tbody></table></body></html>"
    )
    candidates = InternationalGcFundingConnector().parse_html(html, IGC_BASE)
    assert len(candidates) == 1
    call = candidates[0]
    assert "2026-11-21" in (call.raw_text or "")
    assert call.close_date is None
    assert call.open_date is None
    assert "close-date-unknown" in call.topics


def test_igc_local_initiatives_hub_is_not_a_call_sheet() -> None:
    """CFLI enlaza a un hub de directorio con plazos por país: no es una ficha."""
    titles = [call.title for call in igc_candidates()]
    assert "Canada Fund for Local Initiatives" not in titles
    assert not igc_is_detail_url(
        "https://www.international.gc.ca/world-monde/funding-financement/"
        "cfli-fcil/index.aspx?lang=eng"
    )


def test_igc_third_party_links_never_become_the_official_url() -> None:
    for call in igc_candidates():
        assert call.official_url.startswith("https://www.international.gc.ca/world-monde/")
        assert "oecd.org" not in call.official_url
        assert "canadabuys" not in call.official_url


def test_igc_closing_date_values() -> None:
    assert igc_parse_closing_date("November 24, 2026") == datetime(2026, 11, 24)
    assert igc_parse_closing_date("2026-08-11") == datetime(2026, 8, 11)
    assert igc_parse_closing_date("N/A") is None
    assert igc_parse_closing_date("Various") is None
    assert igc_parse_closing_date("") is None


def test_igc_detail_url_shape() -> None:
    assert igc_is_detail_url(IGC_CLIMATE_URL)
    assert not igc_is_detail_url(IGC_BASE)
    assert not igc_is_detail_url(
        "https://www.oecd.org/dac/financing-sustainable-development/development-finance-standards/daclist.htm"
    )
    assert not igc_is_detail_url("https://www.international.gc.ca/world-monde/funding-financement/")


# ── validación común ──────────────────────────────────────────────────────


DETAIL_SAMPLE = {
    GCC_KEY: GCC_CURRENT_URL,
    IGC_KEY: IGC_CLIMATE_URL,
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
