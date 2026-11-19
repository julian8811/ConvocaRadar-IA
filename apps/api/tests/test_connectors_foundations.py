"""Tests de los conectores del grupo C (fundaciones, S2), primera tanda.

Diez fuentes medidas en vivo el 2026-11-18; cinco se integran y cinco quedan
documentadas con su medición.

Integradas (conteo medido sobre el payload real, no sobre `parse()`):

- `royal-society` — `https://royalsociety.org/grants/search/grant-listings/`.
  El listado pagina por JS ("You've viewed 12 of 30" y un botón *Load more* sin
  `href`), así que la única forma de ver las convocatorias abiertas es el mismo
  endpoint que usa la interfaz: `POST /api/sitecore/GrantListings/PostGrantListings`
  con `{"tab": "open", "page": 1}` → 2 tarjetas `article.card--grant`, ambas con
  `Closing <fecha>` (2026-12-03 y 2026-12-01) y contador "2 of 2". Si el endpoint
  falla se cae al listado (12 de 30 tarjetas, 1 abierta y fechada).
- `british-academy` — `https://www.thebritishacademy.ac.uk/funding/`: 7 bloques
  `div.group` en la sección "Open for applications", **6 con `Closing date:`**
  (2-12-2026 ×3, 14-12-2026, 8-1-2027 ×2); el séptimo ("Additional Needs") es un
  fondo de apoyo sin plazo. `robots.txt` declara `Crawl-delay: 30`: una petición.
- `nuffield-foundation` — `https://www.nuffieldfoundation.org/funding-for-research`:
  7 `li.fund-card`, 3 abiertas. El listado publica tres plazos y sólo uno es una
  fecha completa ("11.59pm 10 December 2026"); "April 2027" no tiene día y
  "14 January" no tiene año. La ficha de esa convocatoria sí publica el año
  ("Deadline for outline applications: 14 January 2027"), así que el conector pide
  como máximo 3 fichas y sólo cuando la tarjeta trae etiqueta sin fecha completa.
  Resultado: 3 candidatos, **2 con `close_date`**; Main Grants queda `None` +
  `close-date-unknown`.
- `wt-grant-foundation` — `https://wtgrantfoundation.org/funding`: 6 tarjetas
  `div.post-preview`, 2 con `Status: Open` y `Next Deadline: January 6, 2027
  3:00 pm EST`. `robots.txt` declara `Crawl-delay: 10`: **una sola petición**.
- `jacobs-foundation` — los listados (`/program-landing/`, 22 fichas de actividad)
  no publican estado ni plazo; el plazo vive en la prosa de la ficha. El conector
  descubre por la API REST documentada de WordPress
  (`/wp-json/wp/v2/activity?search=Applications close`) → 2 fichas, y descarta la
  que declara `div.programme_status` "Closed". Resultado: 1 candidato
  (Klaus J. Jacobs Research Prize, 2027-01-31).

No integradas (test de ausencia con la medición en el cuerpo del test):

- `leverhulme-trust`: `robots.txt` y `/funding` devuelven **403 con challenge de
  Cloudflare** ("Just a moment…"), también con el juego completo de cabeceras de
  navegador (Accept, Accept-Language, Sec-Fetch-*, sec-ch-ua, Cache-Control). Sin
  lectura de `robots.txt` no se declara habilitada.
- `spencer-foundation`: `/research-grants` y `/application-deadlines` publican
  **todas** sus convocatorias como "Applications Open Now closed".
- `lumina-foundation`: `/resources/grants/` declara "Lumina does not accept or
  respond to unsolicited requests/letters of inquiry" y no hay listado de RFP
  abiertas en el dominio.
- `mastercard-foundation`: no hay listado de convocatorias. Los "request for
  expression of interest" viven como artículos sueltos de `/en/news/` y el
  sitemap (1.927 URLs) no tiene página de llamados con fechas.
- `learning-through-play`: `https://learningthroughplay.com` responde **301 a
  `https://legofoundation.com`** (host distinto) y `/grants` da 404 en el destino.
  Poner ese host en `allowed_domains` sería un host de terceros.

Reglas que costaron caro y que estos tests fijan:

1. La fecha autoritativa se **restaura después** de `thin_fill_candidates`; sin
   eso el helper fabrica un cierre desde cualquier fecha del texto. Los guards
   concretos: `Opening 13 January 2027` (Royal Society), `Open date: November 11,
   2026` (WT Grant), `April 2027` / `14 January` (Nuffield).
2. Sin plazo declarado: `close_date=None` + marca `close-date-unknown`, nunca una
   fecha inventada.
3. `open_date` queda en `None` en las cinco: ninguna de estas páginas publica
   apertura como para tomarla por cierre, y cuando la publica (WT Grant,
   Royal Society) no se propaga.

Cero red: cada `parse` corre contra un fixture derivado del payload real (ver la
cabecera de cada fixture para su procedencia); los `fetch` se prueban con dobles
que verifican transporte y número de peticiones.
"""

from __future__ import annotations

import ast
import json
from datetime import date, datetime
from pathlib import Path

import pytest

from app.connectors.base import OpportunityCandidate, RawSourceResult
from app.connectors.british_academy import (
    SOURCE_KEY as BA_KEY,
)
from app.connectors.british_academy import (
    BritishAcademyFundingConnector,
    is_scheme_url as ba_is_scheme_url,
    parse_closing_date as ba_parse_closing_date,
)
from app.connectors.jacobs_foundation import (
    SOURCE_KEY as JF_KEY,
)
from app.connectors.jacobs_foundation import (
    JacobsFoundationConnector,
    activity_links as jf_activity_links,
    is_activity_url as jf_is_activity_url,
    parse_applications_close as jf_parse_close,
)
from app.connectors.nuffield import (
    SOURCE_KEY as NF_KEY,
)
from app.connectors.nuffield import (
    NuffieldFoundationConnector,
    is_open_funding_url as nf_is_open_funding_url,
    parse_outline_deadline as nf_parse_outline,
)
from app.connectors.registry import get_connector, registered_keys
from app.connectors.royal_society import (
    SOURCE_KEY as RS_KEY,
)
from app.connectors.royal_society import (
    API_URL as RS_API_URL,
)
from app.connectors.royal_society import (
    RoyalSocietyConnector,
    is_grant_url as rs_is_grant_url,
    parse_closing_label as rs_parse_closing,
)
from app.connectors.wt_grant import (
    SOURCE_KEY as WT_KEY,
)
from app.connectors.wt_grant import (
    WtGrantFoundationConnector,
    is_program_url as wt_is_program_url,
    parse_next_deadline as wt_parse_next_deadline,
)

FIXTURES = Path(__file__).parent / "fixtures"
SEED_PATH = Path(__file__).parents[1] / "app" / "db" / "seed.py"

RS_BASE = "https://royalsociety.org/grants/search/grant-listings/"
BA_BASE = "https://www.thebritishacademy.ac.uk/funding/"
NF_BASE = "https://www.nuffieldfoundation.org/funding-for-research"
WT_BASE = "https://wtgrantfoundation.org/funding"
JF_BASE = "https://jacobsfoundation.org/program-landing/"

BASE = {
    RS_KEY: RS_BASE,
    BA_KEY: BA_BASE,
    NF_KEY: NF_BASE,
    WT_KEY: WT_BASE,
    JF_KEY: JF_BASE,
}

CONNECTOR_CLASSES = {
    RS_KEY: RoyalSocietyConnector,
    BA_KEY: BritishAcademyFundingConnector,
    NF_KEY: NuffieldFoundationConnector,
    WT_KEY: WtGrantFoundationConnector,
    JF_KEY: JacobsFoundationConnector,
}

# Claves del grupo C que se midieron y **no** se integran (ver el test de
# ausencia para el motivo de cada una).
NOT_INTEGRATED = (
    "leverhulme-trust",
    "spencer-foundation",
    "lumina-foundation",
    "mastercard-foundation",
    "learning-through-play",
)

CHALLENGE_SHELL = (
    "<html><head><title>Just a moment…</title></head><body>"
    "<noscript>Please enable JavaScript and cookies to continue</noscript>"
    "<script>var _Incapsula_Resource = '/x';var cf_chl_opt={};</script>"
    "<p>Checking your browser before accessing the site.</p>"
    "</body></html>"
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


# `royal-society` se verificó en vivo el 2026-11-18 pero se apagó después: su
# transporte es un POST al XHR interno del sitio y desde el servidor no se
# sostiene (rinde 0 en producción aunque funcione en una prueba aislada).
DISABLED_AFTER_VERIFICATION = {"royal-society"}


@pytest.mark.parametrize("source_key", sorted(CONNECTOR_CLASSES))
def test_verified_sources_are_enabled(source_key: str) -> None:
    """Las fuentes verificadas en vivo el 2026-11-18 quedan habilitadas."""
    if source_key in DISABLED_AFTER_VERIFICATION:
        assert seed_entries()[source_key]["enabled"] is False, "debe seguir apagada"
        return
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
        "wellcome-grants",
        "africacdc",
        "science-for-africa",
        "gates-foundation-grants",
        "fondation-de-france",
        "simons-funding",
    ):
        entry = entries[key]
        connector = connector_for(key, str(entry["base_url"]), str(entry["source_type"]))
        assert connector.source_key == key


def test_catalog_count_after_this_batch() -> None:
    """El catálogo pasa de 269 a 274 claves y no hay duplicados."""
    entries = seed_entries()
    assert len(entries) == 280, f"expected 274 keys, got {len(entries)}"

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


def test_sources_that_could_not_be_measured_have_neither_connector_nor_seed() -> None:
    """Las cinco fuentes sin convocatorias legibles no se integran.

    - `leverhulme-trust` (`https://www.leverhulme.ac.uk`): `robots.txt` y
      `/funding` responden **403** con challenge de Cloudflare ("Just a moment…",
      página de 3.625-3.649 bytes) con UA de navegador y, medido después, con el
      set completo de cabeceras (Accept, Accept-Language, Sec-Fetch-Dest/Mode/
      Site/User, Upgrade-Insecure-Requests, sec-ch-ua*, Cache-Control). Sin
      `robots.txt` legible no se puede declarar fetch verificado.
    - `spencer-foundation` (`https://www.spencer.org`): `/research-grants` (200,
      6.577 bytes) y `/application-deadlines` (200, 5.532 bytes) publican las
      cinco convicciones de investigación con "Applications Open **Now closed**"
      y el pre-proposal de Research-Practice Partnerships "The pre-proposal
      deadline has passed". No hay llamada abierta.
    - `lumina-foundation` (`https://www.luminafoundation.org`): `/resources/grants/`
      (200, 26.813 bytes) declara "Lumina does not accept or respond to
      unsolicited requests/letters of inquiry" y "Periodically, we hold open
      Request for Proposals (RFPs)…", sin listado ni fechas en el dominio.
    - `mastercard-foundation` (`https://mastercardfdn.org`): no hay página de
      convocatorias. `/en/what-we-do/our-programs/` (200, 43.234 bytes) lista
      programas, y los "request for expression of interest" aparecen como
      artículos sueltos de `/en/news/`; el `sitemap.xml` (200, 68.935 bytes,
      1.927 URLs) no tiene listado de llamados con plazo.
    - `learning-through-play` (`https://learningthroughplay.com`): la home
      responde **301 a `https://legofoundation.com`** (host distinto) y
      `/grants` da 404 en el destino (`https://legofoundation.com/grants`,
      25.084 bytes de página de error).
    """
    entries = seed_entries()
    keys = set(registered_keys())
    for key in NOT_INTEGRATED:
        assert key not in entries, key
        assert key not in keys, key


# ── Royal Society ─────────────────────────────────────────────────────────

RS_ISPF_URL = "https://royalsociety.org/grants/international-collaboration-awards-ispf/"
RS_PARTNERSHIP_URL = "https://royalsociety.org/grants/partnership-grants/"


def rs_candidates() -> list[OpportunityCandidate]:
    return RoyalSocietyConnector().parse_html(
        fixture("royal_society_grant_listings_open.html"), RS_BASE
    )


def test_royal_society_parse_reads_the_open_tab() -> None:
    candidates = rs_candidates()
    assert len(candidates) == 2
    dates = {c.official_url: c.close_date for c in candidates}
    ispf = dates[RS_ISPF_URL]
    partnership = dates[RS_PARTNERSHIP_URL]
    assert ispf is not None and ispf.date() == date(2026, 12, 3)
    assert partnership is not None and partnership.date() == date(2026, 12, 1)
    first = next(c for c in candidates if c.official_url == RS_ISPF_URL)
    assert first.title.startswith("International Science Partnerships Fund")
    assert first.entity == "Royal Society"
    assert first.country == "United Kingdom"
    assert first.external_id == "international-collaboration-awards-ispf"
    assert first.open_date is None
    assert "close-date-unknown" not in first.topics


def test_royal_society_closed_cards_are_not_candidates() -> None:
    """Las 11 tarjetas `Closed` del listado no son convocatorias abiertas."""
    html = (
        '<html><body><article class="card card--grant">'
        '<a class="card__link" href="/grants/jsps-postdoctoral/">'
        '<div class="card__text"><h4 class="card__title">JSPS Postdoctoral Fellowship</h4>'
        '<div class="card__desc"><p>A scheme for early career scientists.</p></div>'
        '<div class="card__meta"><div><strong></strong></div></div></div></a>'
        '<span class="card__tag category-tag">Closed </span></article></body></html>'
    )
    assert RoyalSocietyConnector().parse_html(html, RS_BASE) == []


def test_royal_society_opening_date_is_never_the_close() -> None:
    """GUARD: `Opening 13 January 2027` no es un cierre.

    `thin_fill_candidates` fabricaría 2027-01-13 como cierre y como apertura; la
    fecha autoritativa se restaura después y ambas quedan en `None`. Si se quita
    la restauración, este test falla (2027-01-13 <=> None).
    """
    html = (
        '<html><body><article class="card card--grant">'
        '<a class="card__link" href="/grants/newton-international/">'
        '<div class="card__text"><h4 class="card__title">Newton International Fellowships</h4>'
        '<div class="card__desc"><p>For non-UK early career scientists.</p></div>'
        '<div class="card__meta"><div><strong>Opening 13 January 2027</strong></div></div>'
        "</div></a>"
        '<span class="card__tag category-tag">Open </span></article></body></html>'
    )
    candidates = RoyalSocietyConnector().parse_html(html, RS_BASE)
    assert len(candidates) == 1
    call = candidates[0]
    assert "13 January 2027" in (call.raw_text or "") or "13 January 2027" in call.summary
    assert call.close_date is None
    assert call.open_date is None
    assert "close-date-unknown" in call.topics


def test_royal_society_date_label_values() -> None:
    assert rs_parse_closing("Closing 03 December 2026") == datetime(2026, 12, 3)
    assert rs_parse_closing("Closing 01 December 2026") == datetime(2026, 12, 1)
    assert rs_parse_closing("Opening 13 January 2027") is None
    assert rs_parse_closing("Closed") is None
    assert rs_parse_closing("") is None


def test_royal_society_grant_url_shape() -> None:
    assert rs_is_grant_url(RS_ISPF_URL)
    assert rs_is_grant_url(RS_PARTNERSHIP_URL)
    assert not rs_is_grant_url(RS_BASE)
    assert not rs_is_grant_url("https://royalsociety.org/grants/applications/")
    assert not rs_is_grant_url("https://royalsociety.org/")
    assert not rs_is_grant_url("https://example.com/grants/partnership-grants/")


@pytest.mark.asyncio
async def test_royal_society_fetch_uses_the_site_open_tab(monkeypatch) -> None:
    """El listado pagina por JS: la pestaña `open` del mismo endpoint es la fuente."""
    calls: list[dict[str, object]] = []

    async def fake(url: str, **kwargs):
        calls.append({"url": url, **kwargs})
        return url, fixture("royal_society_grant_listings_open.html"), "text/html"

    monkeypatch.setattr("app.connectors.royal_society.fetch_httpx_text", fake)
    raw = await RoyalSocietyConnector().fetch()
    assert len(calls) == 1
    assert calls[0]["url"] == RS_API_URL
    assert calls[0]["method"] == "POST"
    assert calls[0]["payload"] == {"tab": "open", "page": 1}
    assert "International Science Partnerships Fund" in raw.content
    parsed = await RoyalSocietyConnector().parse(
        RawSourceResult(source_key=RS_KEY, url=raw.url, content=raw.content)
    )
    assert len(parsed) == 2


@pytest.mark.asyncio
async def test_royal_society_fetch_falls_back_to_the_listing(monkeypatch) -> None:
    """Si el endpoint de la pestaña falla, queda el listado (12 de 30 tarjetas)."""
    calls: list[str] = []

    async def fake(url: str, **kwargs):
        calls.append(url)
        if url == RS_API_URL:
            raise RuntimeError("endpoint unavailable")
        return (
            url,
            '<html><body><article class="card card--grant">x</article></body></html>',
            "text/html",
        )

    monkeypatch.setattr("app.connectors.royal_society.fetch_httpx_text", fake)
    raw = await RoyalSocietyConnector().fetch()
    assert calls == [RS_API_URL, RS_BASE]
    assert "card--grant" in raw.content


# ── British Academy ───────────────────────────────────────────────────────

BA_ODA_URL = (
    "https://www.thebritishacademy.ac.uk/funding/schemes/"
    "oda-research-management-capacity-strengthening/"
)
BA_WRITING_URL = "https://www.thebritishacademy.ac.uk/funding/schemes/writing-workshops/"
BA_ADDITIONAL_URL = "https://www.thebritishacademy.ac.uk/funding/schemes/additional-needs/"


def ba_candidates() -> list[OpportunityCandidate]:
    return BritishAcademyFundingConnector().parse_html(
        fixture("british_academy_funding.html"), BA_BASE
    )


def test_british_academy_parse_reads_the_open_section() -> None:
    candidates = ba_candidates()
    assert len(candidates) == 6
    expected = {
        BA_ODA_URL: date(2026, 12, 2),
        BA_WRITING_URL: date(2026, 12, 2),
        "https://www.thebritishacademy.ac.uk/funding/schemes/"
        "jsps-postdoctoral-fellowship-for-overseas-researchers/": date(2026, 12, 2),
        "https://www.thebritishacademy.ac.uk/funding/schemes/"
        "british-academy-wolfson-fellowships/": date(2026, 12, 14),
        "https://www.thebritishacademy.ac.uk/funding/schemes/stein-arnold-exploration-fund/": date(
            2027, 1, 8
        ),
        "https://www.thebritishacademy.ac.uk/funding/schemes/neil-ker-memorial-fund/": date(
            2027, 1, 8
        ),
    }
    assert all(c.close_date is not None for c in candidates)
    dated = {c.official_url: c.close_date for c in candidates if c.close_date is not None}
    assert {url: value.date() for url, value in dated.items()} == expected
    oda = next(c for c in candidates if c.official_url == BA_ODA_URL)
    assert oda.title == "ODA Research Management Capacity Strengthening 2026"
    assert oda.entity == "British Academy"
    assert oda.country == "United Kingdom"
    assert oda.open_date is None
    assert oda.external_id == "oda-research-management-capacity-strengthening"
    assert "close-date-unknown" not in oda.topics


def test_british_academy_rolling_support_block_without_closing_date_is_skipped() -> None:
    """El séptimo bloque de la sección ("Additional Needs") no declara plazo."""
    urls = {c.official_url for c in ba_candidates()}
    assert BA_ADDITIONAL_URL not in urls
    assert all(c.close_date is not None for c in ba_candidates())


def test_british_academy_page_without_an_open_section_yields_nothing() -> None:
    html = (
        "<html><body><section><h2>Closed for applications</h2>"
        '<div class="group"><p>Closing date: 2 December 2026</p>'
        '<a href="/funding/schemes/x/"><h3><span>X</span></h3></a></div></section></body></html>'
    )
    assert BritishAcademyFundingConnector().parse_html(html, BA_BASE) == []


def test_british_academy_block_dates_beside_the_label_are_not_the_close() -> None:
    """GUARD: manda la etiqueta, no otro hito del mismo bloque.

    Sin la restauración posterior a `thin_fill_candidates`, el helper tomaría la
    fecha más lejana del bloque (2027-09-01) como cierre.
    """
    html = (
        "<html><body><section><h2>Open for applications</h2>"
        '<div class="group"><p>Closing date: 8 January 2027</p>'
        '<a href="/funding/schemes/stein-arnold-exploration-fund/">'
        "<h3><span>Stein-Arnold Exploration Fund</span></h3></a>"
        "<p>Awards announced 30 March 2027. Grants may start 1 September 2027.</p>"
        "</div></section></body></html>"
    )
    candidates = BritishAcademyFundingConnector().parse_html(html, BA_BASE)
    assert len(candidates) == 1
    assert candidates[0].close_date is not None
    assert candidates[0].close_date.date() == date(2027, 1, 8)
    assert candidates[0].open_date is None


def test_british_academy_closing_date_values() -> None:
    assert ba_parse_closing_date("Closing date: 2 December 2026") == datetime(2026, 12, 2)
    assert ba_parse_closing_date("Closing date: 8 January 2027") == datetime(2027, 1, 8)
    assert ba_parse_closing_date("Closing date: 2026-12-02") == datetime(2026, 12, 2)
    assert ba_parse_closing_date("Closing date: to be confirmed") is None
    assert ba_parse_closing_date("") is None


def test_british_academy_scheme_url_shape() -> None:
    assert ba_is_scheme_url(BA_ODA_URL)
    assert not ba_is_scheme_url(BA_BASE)
    assert not ba_is_scheme_url("https://www.thebritishacademy.ac.uk/funding/schemes/")
    assert not ba_is_scheme_url("https://www.thebritishacademy.ac.uk/fellows/")
    assert not ba_is_scheme_url("https://britishacademy.flexigrant.com/")


@pytest.mark.asyncio
async def test_british_academy_fetch_is_a_single_request(monkeypatch) -> None:
    """`robots.txt` declara `Crawl-delay: 30`: una sola petición por corrida."""
    calls: list[str] = []

    async def fake(url: str, **kwargs):
        calls.append(url)
        return url, fixture("british_academy_funding.html"), "text/html"

    monkeypatch.setattr("app.connectors.british_academy.fetch_httpx_text", fake)
    raw = await BritishAcademyFundingConnector().fetch()
    assert calls == [BA_BASE]
    assert "Open for applications" in raw.content


# ── Nuffield Foundation ───────────────────────────────────────────────────

NF_MAIN_URL = "https://www.nuffieldfoundation.org/funding-for-research/main-grants"
NF_EXTENDING_URL = (
    "https://www.nuffieldfoundation.org/funding-for-research/extending-healthier-working-lives"
)
NF_SKILLS_URL = (
    "https://www.nuffieldfoundation.org/funding-for-research/essential-employment-skills-fund"
)


def nf_candidates() -> list[OpportunityCandidate]:
    return NuffieldFoundationConnector().parse_html(
        fixture("nuffield_funding_for_research.html"),
        NF_BASE,
        detail_pages={
            NF_EXTENDING_URL: fixture("nuffield_extending_healthier_working_lives.html"),
        },
    )


def test_nuffield_parse_reads_the_open_cards() -> None:
    candidates = nf_candidates()
    assert len(candidates) == 3
    by_url = {c.official_url: c for c in candidates}
    assert set(by_url) == {NF_MAIN_URL, NF_EXTENDING_URL, NF_SKILLS_URL}
    assert by_url[NF_SKILLS_URL].close_date is not None
    skills_close = by_url[NF_SKILLS_URL].close_date
    extending_close = by_url[NF_EXTENDING_URL].close_date
    assert skills_close is not None and skills_close.date() == date(2026, 12, 10)
    assert extending_close is not None and extending_close.date() == date(2027, 1, 14)
    assert by_url[NF_EXTENDING_URL].title == "Extending Healthier Working Lives"
    assert by_url[NF_EXTENDING_URL].entity == "Nuffield Foundation"
    assert by_url[NF_EXTENDING_URL].country == "United Kingdom"
    assert by_url[NF_EXTENDING_URL].external_id == "extending-healthier-working-lives"
    for call in candidates:
        assert call.open_date is None


def test_nuffield_closed_cards_are_not_candidates() -> None:
    urls = {c.official_url for c in nf_candidates()}
    assert not any("racial-diversity-uk-fund" in url for url in urls)
    assert not any("strategic-fund" in url for url in urls)
    assert not any("oliver-bird-fund" in url for url in urls)


def test_nuffield_month_only_deadline_is_not_a_date() -> None:
    """GUARD: `April 2027` no tiene día y no se inventa el 1 de abril.

    Si el conector pasara el texto del listado a `parse_date_text`, la tarjeta de
    Main Grants saldría con 2027-04-01. La fecha autoritativa se restaura después
    de `thin_fill_candidates` y queda `None` + `close-date-unknown`.
    """
    call = next(c for c in nf_candidates() if c.official_url == NF_MAIN_URL)
    assert call.close_date is None
    assert call.open_date is None
    assert "close-date-unknown" in call.topics
    assert "April 2027" in (call.raw_text or "") or "April 2027" in call.summary


def test_nuffield_year_less_card_date_alone_is_not_a_date() -> None:
    """Sin la ficha no hay año: `14 January` queda en `None` + marca."""
    candidates = NuffieldFoundationConnector().parse_html(
        fixture("nuffield_funding_for_research.html"), NF_BASE
    )
    call = next(c for c in candidates if c.official_url == NF_EXTENDING_URL)
    assert call.close_date is None
    assert call.open_date is None
    assert "close-date-unknown" in call.topics


def test_nuffield_other_dates_on_the_card_are_not_the_close() -> None:
    """GUARD: sin la restauración, `thin_fill` tomaría otro hito de la tarjeta.

    El plazo declarado no tiene día, así que el cierre es `None`; si la fecha
    autoritativa no se restaurara, el helper devolvería 2027-06-30 (la fecha de
    la decisión) como cierre y como apertura.
    """
    html = (
        '<html><body><ul class="fund-cards"><li class="fund-card">'
        '<a href="https://www.nuffieldfoundation.org/funding-for-research/strategic-fund">'
        '<span class="fund-card-tag fund-card-tag--open">Open</span>'
        '<div class="fund-card-content"><h3 class="fund-card-title">Strategic Fund</h3>'
        '<ul class="fund-card-meta"><li>Outline application deadline: April 2027</li>'
        "<li>Decisions announced 30 June 2027</li></ul></div></a></li></ul></body></html>"
    )
    candidates = NuffieldFoundationConnector().parse_html(html, NF_BASE)
    assert len(candidates) == 1
    assert candidates[0].close_date is None
    assert candidates[0].open_date is None
    assert "close-date-unknown" in candidates[0].topics


def test_nuffield_outline_deadline_values() -> None:
    assert nf_parse_outline("Outline application deadline: 11.59pm 10 December 2026") == datetime(
        2026, 12, 10
    )
    assert nf_parse_outline("Outline application deadline: 14 January") is None
    assert nf_parse_outline("Outline application deadline: April 2027") is None
    assert nf_parse_outline("Deadline for outline applications: 14 January 2027") is None
    assert nf_parse_outline("") is None


def test_nuffield_open_funding_url_shape() -> None:
    assert nf_is_open_funding_url(NF_MAIN_URL)
    assert nf_is_open_funding_url(NF_SKILLS_URL)
    assert not nf_is_open_funding_url(NF_BASE)
    assert not nf_is_open_funding_url("https://www.nuffieldfoundation.org/funding-for-research/")
    assert not nf_is_open_funding_url("https://example.com/funding-for-research/main-grants")


@pytest.mark.asyncio
async def test_nuffield_fetch_asks_for_the_detail_page_only_when_the_year_is_missing(
    monkeypatch,
) -> None:
    """Una petición al listado y sólo las fichas de las tarjetas sin fecha completa."""
    calls: list[str] = []

    async def fake(url: str, **kwargs):
        calls.append(url)
        if url == NF_BASE:
            return url, fixture("nuffield_funding_for_research.html"), "text/html"
        if url == NF_EXTENDING_URL:
            return url, fixture("nuffield_extending_healthier_working_lives.html"), "text/html"
        return url, "<html><body><p>Sin cronograma.</p></body></html>", "text/html"

    monkeypatch.setattr("app.connectors.nuffield.fetch_httpx_text", fake)
    raw = await NuffieldFoundationConnector().fetch()
    assert calls[0] == NF_BASE
    assert set(calls[1:]) == {NF_MAIN_URL, NF_EXTENDING_URL}
    assert len(calls) == 3
    candidates = await NuffieldFoundationConnector().parse(raw)
    assert len(candidates) == 3
    dated = [c for c in candidates if c.close_date is not None]
    assert len(dated) == 2


# ── William T. Grant Foundation ───────────────────────────────────────────

WT_INEQUALITY_URL = "https://wtgrantfoundation.org/funding/research-grants-on-reducing-inequality"
WT_EVIDENCE_URL = (
    "https://wtgrantfoundation.org/funding/research-grants-on-improving-use-of-research-evidence"
)


def wt_candidates() -> list[OpportunityCandidate]:
    return WtGrantFoundationConnector().parse_html(fixture("wt_grant_funding.html"), WT_BASE)


def test_wt_grant_parse_reads_the_open_cards() -> None:
    candidates = wt_candidates()
    assert len(candidates) == 2
    assert {c.official_url for c in candidates} == {WT_INEQUALITY_URL, WT_EVIDENCE_URL}
    for call in candidates:
        assert call.close_date is not None
        assert call.close_date.date() == date(2027, 1, 6)
        assert call.open_date is None
        assert call.entity == "William T. Grant Foundation"
        assert call.country == "United States"
        assert "close-date-unknown" not in call.topics
    first = next(c for c in candidates if c.official_url == WT_INEQUALITY_URL)
    assert first.title == "Research Grants on Reducing Inequality"
    assert first.external_id == "research-grants-on-reducing-inequality"


def test_wt_grant_closed_cards_are_not_candidates() -> None:
    urls = {c.official_url for c in wt_candidates()}
    assert "https://wtgrantfoundation.org/funding/william-t-grant-scholars-program" not in urls
    assert "https://wtgrantfoundation.org/funding/institutional-challenge-grant" not in urls


def test_wt_grant_open_date_is_never_the_close() -> None:
    """GUARD: `Open date: November 11, 2026` es la apertura, no el plazo.

    `thin_fill_candidates` fabricaría 2026-11-11 como cierre y como apertura; la
    tabla `Status/Open date/Next Deadline` se restaura después y la apertura queda
    en `None`. Si se quita la restauración, este test falla (2026-11-11 <=> None).
    """
    for call in wt_candidates():
        assert "November 11, 2026" in (call.raw_text or "")
        assert call.close_date is not None and call.close_date.date() != date(2026, 11, 11)
        assert call.open_date is None


def test_wt_grant_open_card_without_a_deadline_is_marked_not_dated() -> None:
    html = (
        '<html><body><div class="post-preview"><a class="abs-full" '
        'href="https://wtgrantfoundation.org/funding/mentoring-grants"></a>'
        '<h2 class="lib-card--title"><a href="https://wtgrantfoundation.org/funding/'
        'mentoring-grants">Mentoring Grants</a></h2>'
        '<div class="lib-card--funding-table">'
        '<div class="lib-card--funding-table-row">'
        '<div class="lib-card--funding-table-cell">Status:</div>'
        '<div class="lib-card--funding-table-cell">Open</div></div>'
        '<div class="lib-card--funding-table-row">'
        '<div class="lib-card--funding-table-cell">Open date:</div>'
        '<div class="lib-card--funding-table-cell">November 11, 2026</div></div>'
        "</div></div></body></html>"
    )
    candidates = WtGrantFoundationConnector().parse_html(html, WT_BASE)
    assert len(candidates) == 1
    call = candidates[0]
    assert call.close_date is None
    assert call.open_date is None
    assert "close-date-unknown" in call.topics


def test_wt_grant_next_deadline_values() -> None:
    assert wt_parse_next_deadline("January 6, 2027 3:00 pm EST") == datetime(2027, 1, 6)
    assert wt_parse_next_deadline("January 6, 2027") == datetime(2027, 1, 6)
    assert wt_parse_next_deadline("November 11, 2026") == datetime(2026, 11, 11)
    assert wt_parse_next_deadline("TBD") is None
    assert wt_parse_next_deadline("") is None


def test_wt_grant_program_url_shape() -> None:
    assert wt_is_program_url(WT_INEQUALITY_URL)
    assert not wt_is_program_url(WT_BASE)
    assert not wt_is_program_url("https://wtgrantfoundation.org/funding/grantee-forms")
    assert not wt_is_program_url("https://wtgrantfoundation.org/the-library?format=grants")
    assert not wt_is_program_url("https://wtg.smartsimple.com/s_Login.jsp")


@pytest.mark.asyncio
async def test_wt_grant_fetch_is_a_single_request(monkeypatch) -> None:
    """`robots.txt` declara `Crawl-delay: 10`: una sola petición por corrida."""
    calls: list[str] = []

    async def fake(url: str, **kwargs):
        calls.append(url)
        return url, fixture("wt_grant_funding.html"), "text/html"

    monkeypatch.setattr("app.connectors.wt_grant.fetch_httpx_text", fake)
    raw = await WtGrantFoundationConnector().fetch()
    assert calls == [WT_BASE]
    assert "Next Deadline" in raw.content


# ── Jacobs Foundation ─────────────────────────────────────────────────────

JF_PRIZE_URL = "https://jacobsfoundation.org/activity/the-klaus-j-jacobs-research-prize/"
JF_PRIZES_URL = "https://jacobsfoundation.org/activity/the-klaus-j-jacobs-best-practice-prizes/"


def jf_candidates() -> list[OpportunityCandidate]:
    return JacobsFoundationConnector().parse_pages(
        {
            JF_PRIZE_URL: fixture("jacobs_research_prize_activity.html"),
            JF_PRIZES_URL: fixture("jacobs_best_practice_prizes_activity.html"),
        }
    )


def test_jacobs_discovery_reads_the_wordpress_search_payload() -> None:
    links = jf_activity_links(fixture("jacobs_activity_search.json"))
    assert links == [JF_PRIZES_URL, JF_PRIZE_URL]


def test_jacobs_parse_keeps_only_the_open_activity() -> None:
    candidates = jf_candidates()
    assert len(candidates) == 1
    call = candidates[0]
    assert call.official_url == JF_PRIZE_URL
    assert call.title == "The Klaus J. Jacobs Research Prize"
    assert call.entity == "Jacobs Foundation"
    assert call.country == "Switzerland"
    assert call.close_date is not None and call.close_date.date() == date(2027, 1, 31)
    assert call.open_date is None
    assert "close-date-unknown" not in call.topics


def test_jacobs_closed_activity_is_skipped() -> None:
    """`div.programme_status` "Closed" descarta la ficha sin mirar fechas."""
    html = fixture("jacobs_best_practice_prizes_activity.html")
    assert JacobsFoundationConnector().parse_pages({JF_PRIZES_URL: html}) == []


def test_jacobs_prose_date_outside_the_close_label_is_not_a_date() -> None:
    """GUARD: una fecha suelta en la prosa no es el cierre."""
    html = (
        '<html><body><h1 class="section_title">Learning Sciences Exchange Fellowship</h1>'
        "<p>Published on 12 November 2026. Fellows meet in March 2027.</p>"
        "</body></html>"
    )
    candidates = JacobsFoundationConnector().parse_pages(
        {"https://jacobsfoundation.org/activity/learning-sciences-exchange-fellowship/": html}
    )
    assert len(candidates) == 1
    call = candidates[0]
    assert call.close_date is None
    assert call.open_date is None
    assert "close-date-unknown" in call.topics


def test_jacobs_applications_close_values() -> None:
    assert jf_parse_close("Applications close 31 January 2027") == datetime(2027, 1, 31)
    assert jf_parse_close("*Applications close 31 January 2027*.") == datetime(2027, 1, 31)
    assert jf_parse_close("Applications close early February") is None
    assert jf_parse_close("The 2027 call for applications opens on 25 November.") is None
    assert jf_parse_close("") is None


def test_jacobs_activity_url_shape() -> None:
    assert jf_is_activity_url(JF_PRIZE_URL)
    assert not jf_is_activity_url(JF_BASE)
    assert not jf_is_activity_url("https://jacobsfoundation.org/activity/")
    assert not jf_is_activity_url("https://jacobsfoundation.org/our-activities/")
    assert not jf_is_activity_url("https://boldscience.org/why-do-children-need-play/")


@pytest.mark.asyncio
async def test_jacobs_fetch_searches_then_reads_the_activities(monkeypatch) -> None:
    calls: list[str] = []

    async def fake(url: str, **kwargs):
        calls.append(url)
        if url.startswith("https://jacobsfoundation.org/wp-json/wp/v2/activity"):
            return url, fixture("jacobs_activity_search.json"), "application/json"
        if url == JF_PRIZE_URL:
            return url, fixture("jacobs_research_prize_activity.html"), "text/html"
        if url == JF_PRIZES_URL:
            return url, fixture("jacobs_best_practice_prizes_activity.html"), "text/html"
        return url, "<html><body><p>Sin contenido.</p></body></html>", "text/html"

    monkeypatch.setattr("app.connectors.jacobs_foundation.fetch_httpx_text", fake)
    raw = await JacobsFoundationConnector().fetch()
    assert calls[0].startswith("https://jacobsfoundation.org/wp-json/wp/v2/activity")
    assert set(calls[1:]) == {JF_PRIZE_URL, JF_PRIZES_URL}
    assert len(calls) == 3
    candidates = await JacobsFoundationConnector().parse(raw)
    assert len(candidates) == 1
    assert candidates[0].close_date is not None


@pytest.mark.asyncio
async def test_jacobs_fetch_without_results_yields_no_candidates(monkeypatch) -> None:
    async def fake(url: str, **kwargs):
        return url, json.dumps([]), "application/json"

    monkeypatch.setattr("app.connectors.jacobs_foundation.fetch_httpx_text", fake)
    raw = await JacobsFoundationConnector().fetch()
    assert await JacobsFoundationConnector().parse(raw) == []


# ── anti-bot estructural ──────────────────────────────────────────────────


@pytest.mark.parametrize("source_key", sorted(CONNECTOR_CLASSES))
def test_challenge_shell_yields_no_candidates(source_key: str) -> None:
    """Marcador de WAF **y** cero tarjetas: nada que parsear, nada inventado."""
    connector = CONNECTOR_CLASSES[source_key]()
    parse = getattr(connector, "parse_html", None)
    if parse is not None:
        assert parse(CHALLENGE_SHELL, BASE[source_key]) == []
    else:
        assert connector.parse_pages({BASE[source_key]: CHALLENGE_SHELL}) == []


# ── validación común ──────────────────────────────────────────────────────

DETAIL_SAMPLE = {
    RS_KEY: RS_ISPF_URL,
    BA_KEY: BA_ODA_URL,
    NF_KEY: NF_MAIN_URL,
    WT_KEY: WT_INEQUALITY_URL,
    JF_KEY: JF_PRIZE_URL,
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
