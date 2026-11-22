"""Tests de los conectores dedicados de bancos/organismos multilaterales.

Cubre T3/T4/T5 de ``odd/tasks/fuentes-directorio-mundial.md`` (S2):

- ``ungm-notices`` — listado por AJAX del buscador de UNGM.
- ``adb-business-opportunities`` — buscador SearchStax de licitaciones de ADB.
- ``afdb-current-solicitations`` — vista Drupal de solicitudes de AfDB.

Offline total: el parse corre contra los fixtures versionados de
``tests/fixtures/`` (markup real sanitizado, ver la cabecera de cada uno). Cero
red. El pin de ``seed.py`` se lee por AST (solo lectura).

Cobertura pedida (por conector): una convocatoria con cierre real parseada con
``close_date``, descarte del ruido de navegación/adjudicados, ``official_url``
absoluta, challenge anti-bot degradando a ``[]`` (detección estructural:
marcador **y** cero enlaces de detalle), registro/factory/validate y alta en el
catálogo.
"""

from __future__ import annotations

import ast
from datetime import date
from pathlib import Path

import pytest

from app.connectors.adb import (
    LISTING_URL as ADB_LISTING_URL,
    SOURCE_KEY as ADB_KEY,
    AdbBusinessOpportunitiesConnector,
    is_challenge_page as adb_is_challenge,
)
from app.connectors.afdb import (
    BASE_URL as AFDB_BASE_URL,
    SOURCE_KEY as AFDB_KEY,
    AfdbCurrentSolicitationsConnector,
    is_challenge_page as afdb_is_challenge,
)
from app.connectors.base import OpportunityCandidate, RawSourceResult
from app.connectors.registry import get_connector
from app.connectors.ungm import (
    BASE_URL as UNGM_BASE_URL,
    SEARCH_URL as UNGM_SEARCH_URL,
    SOURCE_KEY as UNGM_KEY,
    UngmNoticesConnector,
    is_challenge_page as ungm_is_challenge,
)

FIXTURES = Path(__file__).parent / "fixtures"
UNGM_FRAGMENT = (FIXTURES / "ungm_notice_search.html").read_text(encoding="utf-8")
ADB_PAGE = (FIXTURES / "adb_business_opportunities.html").read_text(encoding="utf-8")
AFDB_PAGE = (FIXTURES / "afdb_current_solicitations.html").read_text(encoding="utf-8")

# Shell de challenge Cloudflare (lo que devuelve HTTP plano en adb.org/afdb.org).
CLOUDFLARE_SHELL = (
    '<!DOCTYPE html><html lang="en-US"><head><title>Just a moment...</title>'
    '<meta name="robots" content="noindex,nofollow">'
    '<script src="/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page/v1"></script>'
    '</head><body><div id="challenge-error-text">Enable JavaScript and cookies'
    "</div></body></html>"
)


def _by_url(cands: list[OpportunityCandidate], needle: str) -> OpportunityCandidate:
    for cand in cands:
        if needle in cand.official_url:
            return cand
    raise AssertionError(f"no candidate for {needle}: {[c.official_url for c in cands]}")


def _seed_definitions_by_key() -> dict[str, dict]:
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
                    return {item["key"]: item for item in ast.literal_eval(stmt.value)}
    raise AssertionError("source_definitions not found in seed.py")


# ══ UNGM ══════════════════════════════════════════════════════════════════


@pytest.fixture()
def ungm() -> UngmNoticesConnector:
    return UngmNoticesConnector()


@pytest.fixture()
def ungm_candidates(ungm: UngmNoticesConnector) -> list[OpportunityCandidate]:
    return ungm.parse_html(UNGM_FRAGMENT, UNGM_BASE_URL)


def test_ungm_parse_keeps_real_close_date(ungm_candidates) -> None:
    """La fila real 318522 trae deadline 16-Nov-2026 y publicación 16-Oct-2026."""
    cand = _by_url(ungm_candidates, "/Public/Notice/318522")
    assert cand.title == "Gender Expert (Turkish-speaking)"
    assert cand.close_date is not None
    assert cand.close_date.date() == date(2026, 11, 16)
    assert cand.open_date is not None
    assert cand.open_date.date() == date(2026, 10, 16)
    assert cand.entity == "UNDP"
    assert cand.country == "Cyprus"
    assert cand.external_id == "318522"


def test_ungm_every_row_keeps_a_date(ungm_candidates) -> None:
    assert len(ungm_candidates) == 3, [c.official_url for c in ungm_candidates]
    assert all(cand.close_date is not None for cand in ungm_candidates)
    agencies = {cand.entity for cand in ungm_candidates}
    assert agencies == {"UNDP", "UNFPA", "UNICEF"}


def test_ungm_official_url_is_absolute(ungm_candidates) -> None:
    for cand in ungm_candidates:
        assert cand.official_url.startswith("https://www.ungm.org/Public/Notice/")
        assert cand.official_url.removeprefix("https://www.ungm.org/Public/Notice/").isdigit()
        assert cand.external_id in cand.official_url


def test_ungm_noise_links_are_discarded(ungm: UngmNoticesConnector) -> None:
    """Alta de proveedor, listado y paginación no son avisos."""
    noisy = UNGM_FRAGMENT + (
        '<div class="tableDiv">'
        '<a href="/Public/TenderAlertService">UNGM Pro alerts</a>'
        '<a href="/public/Notice">Back to the notice list</a>'
        '<a href="/Public/Notice?page=2">Next page</a>'
        '<a href="/Account/Registration/Individual">Register</a>'
        "</div>"
    )
    cands = ungm.parse_html(noisy, UNGM_BASE_URL)
    assert len(cands) == 3
    for cand in cands:
        assert "/Public/TenderAlertService" not in cand.official_url
        assert "/Account/" not in cand.official_url
        assert "?page=" not in cand.official_url
        assert cand.official_url.rstrip("/") != UNGM_BASE_URL.rstrip("/")


def test_ungm_challenge_shell_yields_no_candidates(ungm: UngmNoticesConnector) -> None:
    assert ungm_is_challenge(CLOUDFLARE_SHELL) is True
    assert ungm.parse_html(CLOUDFLARE_SHELL, UNGM_BASE_URL) == []


def test_ungm_waf_script_on_good_page_is_not_a_challenge(ungm: UngmNoticesConnector) -> None:
    """Marcador + filas reales ≠ challenge (el WAF se inyecta en la página buena)."""
    served = UNGM_FRAGMENT.replace(
        "</div>",
        '<script src="/cdn-cgi/challenge-platform/h/b/scripts/x.js"></script></div>',
        1,
    )
    assert ungm_is_challenge(served) is False
    assert len(ungm.parse_html(served, UNGM_BASE_URL)) == 3


def test_ungm_registered() -> None:
    assert isinstance(get_connector(UNGM_KEY), UngmNoticesConnector)


@pytest.mark.asyncio
async def test_ungm_parse_async_protocol(ungm: UngmNoticesConnector) -> None:
    raw = RawSourceResult(
        source_key=UNGM_KEY, url=UNGM_BASE_URL, content=UNGM_FRAGMENT, content_type="text/html"
    )
    assert len(await ungm.parse(raw)) == 3


@pytest.mark.asyncio
async def test_ungm_validate(ungm: UngmNoticesConnector) -> None:
    good = OpportunityCandidate(
        title="Gender Expert (Turkish-speaking)",
        entity="UNDP",
        country="Cyprus",
        official_url="https://www.ungm.org/Public/Notice/318522",
    )
    assert (await ungm.validate(good)).ok is True

    off_domain = OpportunityCandidate(
        title="Otra cosa",
        entity="UNDP",
        country="Cyprus",
        official_url="https://example.com/Public/Notice/318522",
    )
    res = await ungm.validate(off_domain)
    assert res.ok is False and "detail page" in res.reason

    listing = OpportunityCandidate(
        title="Procurement opportunities",
        entity="United Nations",
        country="International",
        official_url=UNGM_BASE_URL,
    )
    res = await ungm.validate(listing)
    assert res.ok is False and "detail page" in res.reason


@pytest.mark.asyncio
async def test_ungm_fetch_gets_token_then_posts_search(monkeypatch) -> None:
    """GET del listado (antiforgery) → POST al buscador con PageSize 15."""
    calls: list[dict] = []

    async def fake_fetch(url, **kwargs):
        calls.append({"url": url, **kwargs})
        if url == UNGM_BASE_URL:
            return (
                UNGM_BASE_URL,
                '<div><input name="__RequestVerificationToken" type="hidden" '
                'value="token-abc" /></div>',
                "text/html",
            )
        return UNGM_SEARCH_URL, UNGM_FRAGMENT, "text/html"

    monkeypatch.setattr("app.connectors.ungm.fetch_httpx_text", fake_fetch)

    connector = UngmNoticesConnector()
    raw = await connector.fetch()

    assert calls[0]["url"] == UNGM_BASE_URL
    assert calls[0].get("method", "GET") == "GET"
    assert calls[0]["playwright_fallback"] is False

    posts = [call for call in calls if call.get("method") == "POST"]
    # El fragmento trae 3 filas (< PAGE_SIZE): una sola página pedida.
    assert len(posts) == 1
    assert posts[0]["url"] == UNGM_SEARCH_URL
    assert posts[0]["payload"]["PageSize"] == 15
    assert posts[0]["payload"]["PageIndex"] == 0
    assert posts[0]["payload"]["IsActive"] is True
    headers = {key.lower(): value for key, value in posts[0]["headers"].items()}
    assert headers["requestverificationtoken"] == "token-abc"
    assert headers["x-requested-with"] == "XMLHttpRequest"
    assert headers["sec-ch-ua-mobile"] == "?0"

    assert len(await connector.parse(raw)) == 3


@pytest.mark.asyncio
async def test_ungm_fetch_requests_second_page_when_first_is_full(monkeypatch) -> None:
    """Con 15 filas (el máximo del endpoint) se pide la página 2."""
    page = "".join(f'<div class="tableRow" data-noticeid="{index}"></div>' for index in range(15))
    posts: list[dict] = []

    async def fake_fetch(url, **kwargs):
        if url == UNGM_BASE_URL:
            return (
                UNGM_BASE_URL,
                '<input name="__RequestVerificationToken" value="tok" />',
                "text/html",
            )
        posts.append(kwargs)
        return UNGM_SEARCH_URL, page, "text/html"

    monkeypatch.setattr("app.connectors.ungm.fetch_httpx_text", fake_fetch)

    await UngmNoticesConnector().fetch()
    assert [call["payload"]["PageIndex"] for call in posts] == [0, 1]


@pytest.mark.asyncio
async def test_ungm_fetch_without_token_degrades_to_empty(monkeypatch) -> None:
    """Si el GET no trae token (WAF), no se inventa el POST: 0 candidatos."""

    async def fake_fetch(url, **kwargs):
        if kwargs.get("method") == "POST":
            raise AssertionError("sin token no debe postearse el buscador")
        return UNGM_BASE_URL, CLOUDFLARE_SHELL, "text/html"

    monkeypatch.setattr("app.connectors.ungm.fetch_httpx_text", fake_fetch)

    connector = UngmNoticesConnector()
    raw = await connector.fetch()
    assert raw.content == CLOUDFLARE_SHELL
    assert await connector.parse(raw) == []


# ══ ADB ═══════════════════════════════════════════════════════════════════


@pytest.fixture()
def adb() -> AdbBusinessOpportunitiesConnector:
    return AdbBusinessOpportunitiesConnector()


@pytest.fixture()
def adb_candidates(adb) -> list[OpportunityCandidate]:
    return adb.parse_html(ADB_PAGE, ADB_LISTING_URL)


def test_adb_parse_keeps_active_tenders_with_dates(adb_candidates) -> None:
    assert len(adb_candidates) == 3, [c.official_url for c in adb_candidates]
    cand = _by_url(adb_candidates, "e-060160-g0003")
    assert cand.title.startswith("60160-001: GEO/EMU/01")
    assert cand.close_date is not None
    assert cand.close_date.date() == date(2027, 1, 11)
    assert cand.open_date is not None
    assert cand.open_date.date() == date(2026, 11, 11)
    assert cand.entity == "Asian Development Bank"
    assert cand.country == "Georgia"
    assert cand.external_id == "60160-001"


def test_adb_every_candidate_has_a_close_date(adb_candidates) -> None:
    dates = sorted(cand.close_date.date() for cand in adb_candidates)
    assert dates == [date(2026, 12, 10), date(2026, 12, 16), date(2027, 1, 11)]


def test_adb_awarded_rows_are_discarded(adb_candidates) -> None:
    """Los contratos adjudicados ("Deadline: Not Available") no son oportunidades."""
    assert all("48409-002" not in cand.title for cand in adb_candidates)
    assert all("Contracts Awarded" not in cand.categories for cand in adb_candidates)


def test_adb_navigation_links_are_discarded(adb_candidates) -> None:
    for cand in adb_candidates:
        assert "/business/project-procurement" not in cand.official_url
        assert "/projects/tenders" not in cand.official_url
        assert "/terms-use" not in cand.official_url
        assert "favicon" not in cand.official_url


def test_adb_official_url_is_absolute(adb_candidates) -> None:
    for cand in adb_candidates:
        assert cand.official_url.startswith("https://www.adb.org/sites/default/files/tenders/")
        assert cand.official_url.endswith(".pdf")


def test_adb_challenge_shell_yields_no_candidates(adb) -> None:
    assert adb_is_challenge(CLOUDFLARE_SHELL) is True
    assert adb.parse_html(CLOUDFLARE_SHELL, ADB_LISTING_URL) == []


def test_adb_waf_marker_with_results_is_not_a_challenge(adb) -> None:
    served = ADB_PAGE.replace(
        "</head>",
        '<script src="/cdn-cgi/challenge-platform/h/b/scripts/x.js"></script></head>',
        1,
    )
    assert adb_is_challenge(served) is False
    assert len(adb.parse_html(served, ADB_LISTING_URL)) == 3


def test_adb_registered() -> None:
    assert isinstance(get_connector(ADB_KEY), AdbBusinessOpportunitiesConnector)


@pytest.mark.asyncio
async def test_adb_parse_async_protocol(adb) -> None:
    raw = RawSourceResult(
        source_key=ADB_KEY, url=ADB_LISTING_URL, content=ADB_PAGE, content_type="text/html"
    )
    assert len(await adb.parse(raw)) == 3


@pytest.mark.asyncio
async def test_adb_validate(adb) -> None:
    good = OpportunityCandidate(
        title="60160-001: GEO/EMU/01 - Procurement of Electric Multiple Units",
        entity="Asian Development Bank",
        country="Georgia",
        official_url=(
            "https://www.adb.org/sites/default/files/tenders/"
            "e-060160-001-e-060160-g0003-v1-rewrote-ifb.pdf"
        ),
    )
    assert (await adb.validate(good)).ok is True

    off_domain = OpportunityCandidate(
        title="Tender",
        entity="Asian Development Bank",
        country="Georgia",
        official_url="https://example.com/sites/default/files/tenders/x.pdf",
    )
    res = await adb.validate(off_domain)
    assert res.ok is False and "detail page" in res.reason

    landing = OpportunityCandidate(
        title="Project Procurement: Business Opportunities",
        entity="Asian Development Bank",
        country="International",
        official_url="https://www.adb.org/business/project-procurement/business-opportunities",
    )
    res = await adb.validate(landing)
    assert res.ok is False and "detail page" in res.reason


@pytest.mark.asyncio
async def test_adb_fetch_renders_the_listing_url(monkeypatch) -> None:
    captured: dict = {}

    async def fake_render(url, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        return ADB_LISTING_URL, ADB_PAGE, "text/html"

    async def forbidden_httpx(url, **kwargs):
        raise AssertionError("render-first: httpx must not be reached")

    monkeypatch.setattr("app.connectors.adb.render_page_html", fake_render)
    monkeypatch.setattr("app.connectors.adb.fetch_httpx_text", forbidden_httpx)

    connector = AdbBusinessOpportunitiesConnector()
    raw = await connector.fetch()

    # La landing del seed no trae avisos: se pide el buscador que ella enlaza.
    assert captured["url"] == ADB_LISTING_URL
    kwargs = captured["kwargs"]
    assert kwargs["wait_selector"] == ".searchstax-search-result.searchstax-tender-result"
    ready = kwargs["content_ready"]
    assert ready(CLOUDFLARE_SHELL) is False
    assert ready(ADB_PAGE) is True
    assert len(await connector.parse(raw)) == 3


@pytest.mark.asyncio
async def test_adb_fetch_falls_back_to_httpx_and_degrades(monkeypatch) -> None:
    """Sin navegador (CI): el 403 de Cloudflare degrada a [] con log, no revienta."""

    async def unavailable_render(url, **kwargs):
        raise RuntimeError("Playwright/Chromium not available")

    async def fake_httpx(url, **kwargs):
        return ADB_LISTING_URL, CLOUDFLARE_SHELL, "text/html"

    monkeypatch.setattr("app.connectors.adb.render_page_html", unavailable_render)
    monkeypatch.setattr("app.connectors.adb.fetch_httpx_text", fake_httpx)

    connector = AdbBusinessOpportunitiesConnector()
    raw = await connector.fetch()
    assert raw.metadata.get("degraded") == "httpx"
    assert await connector.parse(raw) == []


@pytest.mark.asyncio
async def test_adb_fetch_survives_http_error(monkeypatch) -> None:
    """403 de Cloudflare en httpx: contenido vacío y 0 candidatos, sin excepción."""

    async def unavailable_render(url, **kwargs):
        raise RuntimeError("Playwright/Chromium not available")

    async def failing_httpx(url, **kwargs):
        raise RuntimeError("Client error '403 Forbidden'")

    monkeypatch.setattr("app.connectors.adb.render_page_html", unavailable_render)
    monkeypatch.setattr("app.connectors.adb.fetch_httpx_text", failing_httpx)

    connector = AdbBusinessOpportunitiesConnector()
    raw = await connector.fetch()
    assert raw.content == ""
    assert await connector.parse(raw) == []


# ══ AfDB ══════════════════════════════════════════════════════════════════


@pytest.fixture()
def afdb() -> AfdbCurrentSolicitationsConnector:
    return AfdbCurrentSolicitationsConnector()


@pytest.fixture()
def afdb_candidates(afdb) -> list[OpportunityCandidate]:
    return afdb.parse_html(AFDB_PAGE, AFDB_BASE_URL)


def test_afdb_parse_keeps_close_and_open_dates(afdb_candidates) -> None:
    assert len(afdb_candidates) == 3, [c.official_url for c in afdb_candidates]
    cand = _by_url(afdb_candidates, "procurement-media-monitoring-intelligence-analysis")
    assert cand.title == "Procurement of Media Monitoring, Intelligence and Analysis Services"
    assert cand.close_date is not None
    assert cand.close_date.date() == date(2026, 12, 1)
    assert cand.open_date is not None
    assert cand.open_date.date() == date(2026, 11, 4)
    assert cand.entity == "African Development Bank"
    assert "ADB/RFP/TCGS/2026/0243" in cand.topics


def test_afdb_every_candidate_has_dates(afdb_candidates) -> None:
    closes = sorted(cand.close_date.date() for cand in afdb_candidates)
    assert closes == [date(2026, 11, 11), date(2026, 11, 25), date(2026, 12, 1)]
    opens = sorted(cand.open_date.date() for cand in afdb_candidates)
    assert opens == [date(2026, 10, 29), date(2026, 11, 4), date(2026, 11, 4)]


def test_afdb_navigation_and_pager_are_discarded(afdb_candidates) -> None:
    for cand in afdb_candidates:
        assert "/en/about-us/" not in cand.official_url
        assert "?page=" not in cand.official_url
        assert "/fr/" not in cand.official_url
    titles = {cand.title for cand in afdb_candidates}
    for noise in ("Procurement notices", "Prospective solicitations", "next ›"):
        assert noise not in titles


def test_afdb_detail_slug_with_subpath_is_kept(afdb) -> None:
    """Hay fichas reales con subpath («…/<slug>/ndr/…-96761»): no son ruido.

    Medido en la página 1 del 2026-11-16: 2 de 18 filas usan esa forma. Una
    regex de "un solo segmento" las descartaba en silencio (16 de 18).
    """
    html = """
    <div class="view view-corporate-procurement">
      <div class=" col-xs-12 col-sm-12 col-md-4 col-lg-4">
        <div class="views-field views-field-title"><span class="field-content"><a href="/en/corporate-procurement/supply-delivery-and-implementation-integrated-npm/ndr/ids-and-advanced-threat-detection-platform-96761">Supply, delivery and implementation of an integrated NPM/NDR/IDS platform</a></span></div>
        <div class="views-field views-field-field-procurement-reference"><div class="field-content">ADB/ITB/TCGS/2026/0256</div></div>
        <div class="views-field views-field-field-procurement-end-date"><div class="field-content"><span property="dc:date" content="2026-12-04T12:00:00+00:00">04-Dec-2026</span></div></div>
      </div>
    </div>
    """
    cands = afdb.parse_html(html, AFDB_BASE_URL)
    assert len(cands) == 1
    assert cands[0].official_url.startswith("https://www.afdb.org/en/corporate-procurement/")
    assert "ndr" in cands[0].official_url
    assert cands[0].close_date is not None and cands[0].close_date.date() == date(2026, 12, 4)


def test_afdb_official_url_is_absolute(afdb_candidates) -> None:
    for cand in afdb_candidates:
        assert cand.official_url.startswith("https://www.afdb.org/en/corporate-procurement/")
        assert cand.external_id and cand.external_id in cand.official_url


def test_afdb_challenge_shell_yields_no_candidates(afdb) -> None:
    assert afdb_is_challenge(CLOUDFLARE_SHELL) is True
    assert afdb.parse_html(CLOUDFLARE_SHELL, AFDB_BASE_URL) == []


def test_afdb_waf_marker_with_rows_is_not_a_challenge(afdb) -> None:
    served = AFDB_PAGE.replace(
        "</head>",
        '<script src="/cdn-cgi/challenge-platform/h/b/scripts/x.js"></script></head>',
        1,
    )
    assert afdb_is_challenge(served) is False
    assert len(afdb.parse_html(served, AFDB_BASE_URL)) == 3


def test_afdb_registered() -> None:
    assert isinstance(get_connector(AFDB_KEY), AfdbCurrentSolicitationsConnector)


@pytest.mark.asyncio
async def test_afdb_parse_async_protocol(afdb) -> None:
    raw = RawSourceResult(
        source_key=AFDB_KEY, url=AFDB_BASE_URL, content=AFDB_PAGE, content_type="text/html"
    )
    assert len(await afdb.parse(raw)) == 3


@pytest.mark.asyncio
async def test_afdb_validate(afdb) -> None:
    good = OpportunityCandidate(
        title="Procurement of Media Monitoring, Intelligence and Analysis Services",
        entity="African Development Bank",
        country="Africa",
        official_url=(
            "https://www.afdb.org/en/corporate-procurement/"
            "procurement-media-monitoring-intelligence-analysis-98241"
        ),
    )
    assert (await afdb.validate(good)).ok is True

    off_domain = OpportunityCandidate(
        title="Solicitation",
        entity="African Development Bank",
        country="Africa",
        official_url="https://example.com/en/corporate-procurement/algo",
    )
    res = await afdb.validate(off_domain)
    assert res.ok is False and "detail page" in res.reason

    listing = OpportunityCandidate(
        title="Current solicitations",
        entity="African Development Bank",
        country="Africa",
        official_url=AFDB_BASE_URL,
    )
    res = await afdb.validate(listing)
    assert res.ok is False and "detail page" in res.reason


@pytest.mark.asyncio
async def test_afdb_fetch_renders_first(monkeypatch) -> None:
    captured: dict = {}

    async def fake_render(url, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        return AFDB_BASE_URL, AFDB_PAGE, "text/html"

    async def forbidden_httpx(url, **kwargs):
        raise AssertionError("render-first: httpx must not be reached")

    monkeypatch.setattr("app.connectors.afdb.render_page_html", fake_render)
    monkeypatch.setattr("app.connectors.afdb.fetch_httpx_text", forbidden_httpx)

    connector = AfdbCurrentSolicitationsConnector()
    raw = await connector.fetch()

    assert captured["url"] == AFDB_BASE_URL
    ready = captured["kwargs"]["content_ready"]
    assert ready(CLOUDFLARE_SHELL) is False
    assert ready(AFDB_PAGE) is True
    assert len(await connector.parse(raw)) == 3


@pytest.mark.asyncio
async def test_afdb_fetch_falls_back_to_httpx_and_degrades(monkeypatch) -> None:
    async def unavailable_render(url, **kwargs):
        raise RuntimeError("Playwright/Chromium not available")

    async def fake_httpx(url, **kwargs):
        return AFDB_BASE_URL, CLOUDFLARE_SHELL, "text/html"

    monkeypatch.setattr("app.connectors.afdb.render_page_html", unavailable_render)
    monkeypatch.setattr("app.connectors.afdb.fetch_httpx_text", fake_httpx)

    # Motor httpx explícito: con el default (curl_cffi) el orden es static→render,
    # cubierto en tests/test_fetch_engine_curl_cffi.py. Este caso pinnea el camino
    # clásico sin navegador: render → httpx → degradado.
    connector = AfdbCurrentSolicitationsConnector(connector_config={"fetch_engine": "httpx"})
    raw = await connector.fetch()
    assert raw.metadata.get("degraded") == "httpx"
    assert await connector.parse(raw) == []


# ══ alta en el catálogo + factory ═════════════════════════════════════════


def test_seed_entries() -> None:
    defs = _seed_definitions_by_key()

    ungm = defs[UNGM_KEY]
    assert ungm["name"] == "UNGM Notices"
    assert ungm["base_url"] == UNGM_BASE_URL
    assert ungm["allowed_domains"] == ["ungm.org", "www.ungm.org"]
    assert ungm["source_type"] == "html"
    assert ungm["region"] == "Global"
    assert ungm["scraping_frequency"] == "daily"
    # Fetch verificado en vivo (2026-11-16): GET + POST del buscador.
    assert ungm["enabled"] is True

    adb = defs[ADB_KEY]
    assert adb["name"] == "ADB Business Opportunities"
    assert adb["base_url"] == (
        "https://www.adb.org/business/project-procurement/business-opportunities"
    )
    assert adb["allowed_domains"] == ["adb.org", "www.adb.org"]
    assert adb["source_type"] == "html"
    assert adb["region"] == "Asia"
    # Apagada por decisión del usuario (2026-11-17): rinde 0 porque Cloudflare
    # da 403 también al navegador. Ver el comentario en seed.py.
    assert adb["enabled"] is False

    afdb = defs[AFDB_KEY]
    assert afdb["name"] == "AfDB Current Solicitations"
    assert afdb["base_url"] == AFDB_BASE_URL
    assert afdb["allowed_domains"] == ["afdb.org", "www.afdb.org"]
    assert afdb["source_type"] == "html"
    assert afdb["region"] == "Africa"
    assert afdb["scraping_frequency"] == "daily"
    # Fetch verificado en vivo (2026-11-16): 18 solicitudes, 18 con close_date.
    assert afdb["enabled"] is True


def test_factory_resolves_the_three_connectors() -> None:
    from app.connectors.factory import connector_for

    assert isinstance(connector_for(UNGM_KEY, UNGM_BASE_URL), UngmNoticesConnector)
    assert isinstance(connector_for(ADB_KEY, None), AdbBusinessOpportunitiesConnector)
    assert isinstance(connector_for(AFDB_KEY, None), AfdbCurrentSolicitationsConnector)


def test_factory_keeps_resolving_existing_connectors() -> None:
    """Preserva el comportamiento previo del factory tras sumar los imports."""
    from app.connectors.caf import CafConvocatoriasConnector
    from app.connectors.factory import connector_for
    from app.connectors.world_bank import WorldBankConnector

    assert isinstance(
        connector_for("caf-convocatorias", "https://www.caf.com/es/"), CafConvocatoriasConnector
    )
    assert isinstance(connector_for("world-bank-procurement", None), WorldBankConnector)
