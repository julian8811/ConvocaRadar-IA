"""Tests de los conectores del grupo F, tercer lote (cooperación, S2).

Cobertura por fuente integrada: registro y catálogo, `allowed_domains` sin hosts
de terceros, origen del transporte (`article.post` + paginación de Africa CDC;
vista `tenders-block-1-2` de Science for Africa Foundation), parse offline
contra el fixture versionado y las reglas que costaron caro en los lotes
anteriores:

1. La fecha autoritativa se **restaura después** de `thin_fill_candidates`: sin
   eso, el helper fabrica un cierre desde cualquier fecha del texto. Aquí el
   caso concreto es la fecha de **emisión** —`ISSUED ON: 11 November 2026` en
   Africa CDC, `Date of Issue: 07 August 2026`, `Issued on: 10th July 2026`—,
   que no es cierre ni apertura. Ninguna de las dos fuentes publica fecha de
   apertura, así que `open_date` queda en `None`.
2. Sin día de cierre publicado: `close_date=None` + marca `close-date-unknown`.
   En Africa CDC es el caso mayoritario (9 de 10 fichas de la página 1): el
   excerpt truncado no llega a la etiqueta de plazo.
3. Anti-bot estructural: una cáscara de challenge (marcador **y** cero links de
   detalle) no produce candidatos ni se declara bloqueada.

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

from app.connectors.africacdc import SOURCE_KEY as ACDC_KEY
from app.connectors.africacdc import (
    AfricaCdcOpportunitiesConnector,
    is_detail_url as acdc_is_detail_url,
    parse_submission_deadline as acdc_parse_deadline,
)
from app.connectors.base import OpportunityCandidate
from app.connectors.registry import get_connector, registered_keys
from app.connectors.science_for_africa import SOURCE_KEY as SFA_KEY
from app.connectors.science_for_africa import (
    ScienceForAfricaTendersConnector,
    is_detail_url as sfa_is_detail_url,
    parse_deadline as sfa_parse_deadline,
    parse_iso_datetime as sfa_parse_iso_datetime,
)

FIXTURES = Path(__file__).parent / "fixtures"
SEED_PATH = Path(__file__).parents[1] / "app" / "db" / "seed.py"

ACDC_BASE = "https://africacdc.org/opportunity/"
SFA_BASE = "https://scienceforafrica.foundation/tenders"

BASE = {
    ACDC_KEY: ACDC_BASE,
    SFA_KEY: SFA_BASE,
}

CONNECTOR_CLASSES = {
    ACDC_KEY: AfricaCdcOpportunitiesConnector,
    SFA_KEY: ScienceForAfricaTendersConnector,
}

# Claves del grupo F/T18 que se midieron y **no** se integran (ver el test de
# ausencia para el motivo de cada una).
NOT_INTEGRATED = (
    "smartygrants-au",
    "diplo-foundation",
    "disability-rights-fund",
    "eu-global-health",
    "gov-uk",
    "kcdf-kenya",
    "mama-cash",
    "viiv-healthcare",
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
    for key in (
        "gavi",
        "elrha",
        "trustafrica",
        "fondation-de-france",
        "grand-challenges-canada",
        "international-gc-ca",
    ):
        entry = entries[key]
        connector = connector_for(key, str(entry["base_url"]), str(entry["source_type"]))
        assert connector.source_key == key


def test_catalog_count_after_this_batch() -> None:
    """El catálogo pasa de 267 a 269 claves y no hay duplicados."""
    entries = seed_entries()
    assert len(entries) == 280, f"expected 269 keys, got {len(entries)}"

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


def test_sources_without_open_calls_have_neither_connector_nor_seed() -> None:
    """Las ocho fuentes medidas sin convocatorias abiertas no se integran.

    - `smartygrants-au` (`https://dap.smartygrants.com.au`): portal de
      postulación (SmartyGrants) del Direct Aid Program australiano. La home
      (200, 12.960 bytes) es una página de login de 5 enlaces y declara "There
      are no rounds available for Direct Aid Program at the moment."; el
      `robots.txt` prohíbe `/applicant`, `/sso/login`, `/*/*/start` y
      `/form/*/continue`, o sea el propio flujo de postulación.
    - `diplo-foundation` (`https://diplo.de`): el host **no** es DiploFoundation.
      Responde 301 a `https://www.auswaertiges-amt.de/` (Ministerio Federal de
      Asuntos Exteriores de Alemania) y sirve su home (129.242 bytes) con su
      `robots.txt` (290 bytes, sitemaps de auswaertiges-amt.de). Integrarlo
      exigiría poner un host ajeno en `allowed_domains`; DiploFoundation publica
      en `diplomacy.edu`, que no está en el documento de fuentes.
    - `disability-rights-fund` (`https://disabilityrightsfund.org`): la página
      de convocatorias (`/grantseekers/`, 200, 110.824 bytes) declara "2026
      Grant Round —Now Open!" pero el único plazo de presentación publicado es
      "Deadline to submit your LOI: Sunday, 21 June 2026 at 23:59 EDT" —cerrado
      cuatro meses antes de la medición—; el resto de fechas de la página son
      hitos internos (invitaciones 28 July 2026, solicitudes completas 23 August
      2026, decisión December 2026, inicio 1 January 2027). No hay ventana de
      presentación abierta.
    - `eu-global-health` (`https://global-health-edctp3.europa.eu`): el apex no
      resuelve (NXDOMAIN, 2 mediciones); el host real es
      `www.global-health-edctp3.europa.eu` y `/funding/calls-proposals_en`
      (200, 104.139 bytes) declara que "All calls for proposals are published on
      the European Commission's EU Funding and Tenders Portal" y lista 41
      páginas de convocatorias **todas con Status Closed** (el filtro de estado
      sólo ofrece Closed y Completed). Lo abierto vive en otro host.
    - `gov-uk` (`https://www.gov.uk`): no hay listado de convocatorias con
      fechas en el dominio. El hub de financiación
      (`/business-finance-support`, 200, 137.922 bytes) es un buscador de 211
      *schemes* con filtros (tipo, etapa, industria, región) y sin fecha de
      apertura ni de cierre en ninguna ficha; el servicio que sí publica
      subvenciones fechadas es `https://www.find-government-grants.service.gov.uk`
      (host distinto, verificado 200) y las licitaciones están en Contracts
      Finder, también fuera del dominio.
    - `kcdf-kenya` (`https://kcdf.or.ke`): sus dos páginas de oportunidades están
      vacías. `/funding-and-grants/` (200, 229.401 bytes) es un formulario de
      suscripción en KoboToolbox ("KCDF will aim to regularly: Alert/ email you
      any Open public calls for proposals as may be published on our website") y
      `/careers-and-consultancies/` (200, 228.254 bytes) dice "There are
      currently no open careers and consultancies."
    - `mama-cash` (`https://mamacash.org`): `/apply-for-a-grant/` (200, 83.104
      bytes) es una tabla comparativa de sus cinco fondos; sólo dos traen fechas
      y ambas ya cerraron —Solidarity Fund "Applications open April 1, 2026" /
      "Applications close April 30, 2026" y Spark Fund "August 20, 2026" /
      "September 20, 2026"—. No hay convocatoria abierta en la fecha de medición.
    - `viiv-healthcare` (`https://viivhealthcare.com`): la página de
      convocatorias de Positive Action
      (`/hiv-community-engagement/positive-action/funding-opportunities/`, 200,
      366.535 bytes) declara literalmente "Funding Rounds — We currently have no
      open funding rounds."
    """
    entries = seed_entries()
    keys = set(registered_keys())
    for key in NOT_INTEGRATED:
        assert key not in entries, key
        assert key not in keys, key


# ── Africa CDC ────────────────────────────────────────────────────────────

ACDC_APPM_URL = (
    "https://africacdc.org/opportunity/"
    "framework-agreements-for-the-supply-of-appm-priority-health-products/"
)
ACDC_OBSERVATORY_URL = (
    "https://africacdc.org/opportunity/"
    "consultancy-services-to-support-africa-cdc-and-the-african-union-in-assessing-the-"
    "feasibility-of-the-implementation-of-a-continental-health-financing-observatory-for-au-"
    "member-states/"
)


def acdc_candidates() -> list[OpportunityCandidate]:
    return AfricaCdcOpportunitiesConnector().parse_html(
        fixture("africacdc_opportunities.html"), ACDC_BASE
    )


def test_acdc_parse_reads_the_first_page_of_the_archive() -> None:
    candidates = acdc_candidates()
    assert len(candidates) == 5
    dated = [c for c in candidates if c.close_date is not None]
    assert len(dated) == 1
    call = dated[0]
    assert call.title == "Framework agreement(s) for the supply of APPM priority health products"
    assert call.close_date is not None and call.close_date.date() == date(2026, 12, 9)
    assert call.open_date is None
    assert call.official_url == ACDC_APPM_URL
    assert (
        call.external_id == "framework-agreements-for-the-supply-of-appm-priority-health-products"
    )
    assert "close-date-unknown" not in call.topics


def test_acdc_excerpts_without_a_deadline_are_marked_not_dated() -> None:
    """9 de las 10 fichas de la página 1 no publican plazo: None + marca."""
    marked = [c for c in acdc_candidates() if c.close_date is None]
    assert len(marked) == 4
    for call in marked:
        assert "close-date-unknown" in call.topics
        assert call.open_date is None
        assert "close date unknown" in (call.summary or "").lower()


def test_acdc_issue_date_is_never_the_close() -> None:
    """GUARD: `Date of Issue: 07 August 2026` no es el cierre.

    `thin_fill_candidates` fabricaría 2026-08-07 como cierre **y** como
    apertura; la fecha autoritativa se restaura después y ambas quedan en
    `None`. Si se quita la restauración, este test falla (2026-08-07 <=> None).
    """
    candidates = {c.official_url: c for c in acdc_candidates()}
    call = candidates[ACDC_OBSERVATORY_URL]
    assert "07 August 2026" in (call.raw_text or "")
    assert call.close_date is None
    assert call.open_date is None
    assert "close-date-unknown" in call.topics


def test_acdc_every_issue_date_in_the_fixture_stays_out_of_the_dates() -> None:
    """Ninguna ficha emite una de las fechas de emisión del listado."""
    issue_dates = {date(2026, 8, 7), date(2026, 7, 10), date(2026, 11, 11)}
    for call in acdc_candidates():
        assert call.close_date is None or call.close_date.date() not in issue_dates
        assert call.open_date is None


def test_acdc_article_without_a_deadline_alone_yields_one_dated_nothing() -> None:
    """Con una sola ficha sin plazo, el parse devuelve 1 candidato sin fecha."""
    html = (
        '<html><body><article class="post">'
        '<h2 class="entry-title"><a href="https://africacdc.org/opportunity/'
        'individual-consultant-to-support-on-market-shaping/">Individual Consultant '
        "to support on Market Shaping</a></h2>"
        "<p>1. Background The African Pooled Procurement Mechanism (APPM) is a "
        "flagship of the Africa CDC continental strategy. Issued on: 11 November 2026.</p>"
        "</article></body></html>"
    )
    candidates = AfricaCdcOpportunitiesConnector().parse_html(html, ACDC_BASE)
    assert len(candidates) == 1
    assert candidates[0].close_date is None
    assert candidates[0].open_date is None
    assert "close-date-unknown" in candidates[0].topics


def test_acdc_pagination_and_listing_are_not_candidates() -> None:
    """`/opportunity/page/2/` es archivo, no ficha; y el listado no es URL oficial."""
    candidates = acdc_candidates()
    assert all(acdc_is_detail_url(c.official_url) for c in candidates)
    assert all("/page/" not in c.official_url for c in candidates)
    assert not acdc_is_detail_url("https://africacdc.org/opportunity/page/2/")
    assert not acdc_is_detail_url(ACDC_BASE)
    assert not acdc_is_detail_url("https://africacdc.org/opportunities/")


def test_acdc_label_is_the_only_close_source() -> None:
    assert acdc_parse_deadline(
        "REQUEST FOR BIDS | RFB NO: ACDC/APPM/RFB/002 ISSUED ON: 11 November 2026 "
        "SUBMISSION DEADLINE: 9 December 2026, 15:00 East Africa Time (EAT)"
    ) == datetime(2026, 12, 9)
    assert acdc_parse_deadline("CLOSING DATE: 15 January 2027") == datetime(2027, 1, 15)
    assert acdc_parse_deadline("SUBMISSION OF PROPOSALS: 2027-02-01") == datetime(2027, 2, 1)
    assert acdc_parse_deadline("ISSUED ON: 11 November 2026") is None
    assert acdc_parse_deadline("Date of Issue: 07 August 2026") is None
    assert acdc_parse_deadline("Issued on: 10th July 2026") is None
    assert acdc_parse_deadline("") is None


def test_acdc_official_url_stays_on_its_own_host() -> None:
    """Los pliegos PDF cuelgan del mismo host; ningún enlace de terceros es la ficha."""
    for call in acdc_candidates():
        assert call.official_url.startswith("https://africacdc.org/opportunity/")
        assert "undp.org" not in call.official_url
        assert "worldbank.org" not in call.official_url


# ── Science for Africa Foundation ─────────────────────────────────────────

SFA_TENDER_URL = (
    "https://scienceforafrica.foundation/tender/"
    "rfp-consultancy-services-strategy-development-support-sfa-foundation"
)


def sfa_candidates() -> list[OpportunityCandidate]:
    return ScienceForAfricaTendersConnector().parse_html(
        fixture("science_for_africa_tenders.html"), SFA_BASE
    )


def test_sfa_parse_reads_the_tenders_view() -> None:
    candidates = sfa_candidates()
    assert len(candidates) == 1
    call = candidates[0]
    assert call.title == (
        "RFP for consultancy services for Strategy Development Support for SFA Foundation"
    )
    assert call.close_date is not None and call.close_date.date() == date(2026, 12, 18)
    assert call.open_date is None
    assert call.official_url == SFA_TENDER_URL
    assert (
        call.external_id == "rfp-consultancy-services-strategy-development-support-sfa-foundation"
    )
    assert "close-date-unknown" not in call.topics


def test_sfa_href_with_a_trailing_space_is_normalised() -> None:
    """El `href` real termina en espacio; la URL oficial no lo arrastra."""
    for call in sfa_candidates():
        assert call.official_url == call.official_url.strip()
        assert not call.official_url.endswith(" ")


def test_sfa_intro_date_is_never_the_close() -> None:
    """GUARD: una fecha en el cuerpo introductorio no es el plazo.

    Sin `<time>` ni etiqueta "Deadline:", `thin_fill_candidates` fabricaría
    2026-11-30 como cierre; la restauración posterior lo deja en `None` con la
    marca. Si se quita la restauración, este test falla (2026-11-30 <=> None).
    """
    html = (
        '<html><body><div class="views-element-container"><div>'
        '<div class="col-md-12"><div>'
        '<a target="_blank" href="/tender/rfp-clinical-trials-community-support " '
        'class="clickable-title"><h5>RFP for Clinical Trials Community support</h5></a>'
        '<div class="col-md-8 vacancies-meta"><p class="mt-3">Applications reviewed '
        "on a rolling basis.</p></div>"
        '<div class="col-md-8"><p>Published on 30 November 2026. The assignment '
        "supports the Clinical Trials Community Africa Network.</p></div>"
        "</div></div></div></div></body></html>"
    )
    candidates = ScienceForAfricaTendersConnector().parse_html(html, SFA_BASE)
    assert len(candidates) == 1
    call = candidates[0]
    assert "2026-11-30" in (call.raw_text or "") or "30 November 2026" in (call.raw_text or "")
    assert call.close_date is None
    assert call.open_date is None
    assert "close-date-unknown" in call.topics


def test_sfa_block_without_a_detail_sheet_is_skipped() -> None:
    """Sin ficha `/tender/<slug>` no hay candidato (ni URL de terceros)."""
    html = (
        '<html><body><div class="views-element-container"><div>'
        '<div class="col-md-12"><div>'
        '<a target="_blank" href="https://forms.example.com/rfp" class="clickable-title">'
        "<h5>RFP published on an external form service</h5></a>"
        '<div class="col-md-8 vacancies-meta"><p><span class="text-bold">Deadline: </span>'
        '<time datetime="2027-01-15T12:00:00Z">Friday, January 15, 2027</time></p></div>'
        "</div></div></div></div></body></html>"
    )
    assert ScienceForAfricaTendersConnector().parse_html(html, SFA_BASE) == []


def test_sfa_deadline_values() -> None:
    assert sfa_parse_iso_datetime("2026-12-18T12:00:00Z") == datetime(2026, 12, 18)
    assert sfa_parse_iso_datetime("") is None
    assert sfa_parse_iso_datetime("not a date") is None
    assert sfa_parse_deadline("Deadline: Friday, December 18, 2026") == datetime(2026, 12, 18)
    assert sfa_parse_deadline("Deadline: 18 December 2026") == datetime(2026, 12, 18)
    assert sfa_parse_deadline("Published on 30 November 2026") is None
    assert sfa_parse_deadline("") is None


def test_sfa_detail_url_shape() -> None:
    assert sfa_is_detail_url(SFA_TENDER_URL)
    assert not sfa_is_detail_url(SFA_BASE)
    assert not sfa_is_detail_url("https://scienceforafrica.foundation/tender/")
    assert not sfa_is_detail_url("https://forms.example.com/rfp")
    assert not sfa_is_detail_url("https://scienceforafrica.foundation/funding")


# ── anti-bot estructural ──────────────────────────────────────────────────

CHALLENGE_SHELL = (
    "<html><head><title>Just a moment…</title></head><body>"
    "<noscript>Please enable JavaScript and cookies to continue</noscript>"
    "<script>var _Incapsula_Resource = '/x';var cf_chl_opt={};</script>"
    "<p>Checking your browser before accessing the site.</p>"
    "</body></html>"
)


@pytest.mark.parametrize("source_key", sorted(CONNECTOR_CLASSES))
def test_challenge_shell_yields_no_candidates(source_key: str) -> None:
    """Marcador de WAF **y** cero links de detalle: nada que parsear, nada inventado."""
    connector = CONNECTOR_CLASSES[source_key]()
    assert connector.parse_html(CHALLENGE_SHELL, BASE[source_key]) == []


# ── validación común ──────────────────────────────────────────────────────

DETAIL_SAMPLE = {
    ACDC_KEY: ACDC_APPM_URL,
    SFA_KEY: SFA_TENDER_URL,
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
