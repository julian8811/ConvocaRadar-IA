"""Tests del conector dedicado `caf-convocatorias` (T2, S2).

Offline total: el parse corre contra el fixture versionado en
`tests/fixtures/caf_convocatorias_listing.html` (markup real del listado, ver
la cabecera del fixture). Cero red, cero escrituras DB (el pin de `seed.py` se
lee por AST, solo lectura).

Cobertura pedida por T2/S2:
  (a) una convocatoria con cierre real queda parseada con `close_date`
      (incluye el caso RE-SET, cierre 2026-11-21 23:59 UTC-5);
  (b) el ruido de navegación (menú, paginación, pie) no produce candidatos;
  (c) `official_url` es absoluta y apunta a la ficha del propio caf.com.
Además: cierre relativo/ausente → `close_date=None` + marca `close-date-unknown`
(nunca una fecha inventada) y el challenge Imperva/Incapsula no genera basura.
"""

from __future__ import annotations

import ast
import sys
import types
from datetime import date
from pathlib import Path

import pytest

from app.connectors import common as connectors_common
from app.connectors.base import OpportunityCandidate, RawSourceResult
from app.connectors.caf import (
    BASE_URL,
    CLOSE_DATE_UNKNOWN_TOPIC,
    SOURCE_KEY,
    CafConvocatoriasConnector,
    is_challenge_page,
)
from app.connectors.registry import get_connector

FIXTURE = Path(__file__).parent / "fixtures" / "caf_convocatorias_listing.html"
LISTING_HTML = FIXTURE.read_text(encoding="utf-8")

RESET_URL = (
    "https://www.caf.com/es/trabaja-con-nosotros/convocatorias/"
    "participa-en-la-convocatoria-re-set-y-restaura-la-biodiversidad-a-traves-del-turismo/"
)


@pytest.fixture()
def connector() -> CafConvocatoriasConnector:
    return CafConvocatoriasConnector()


@pytest.fixture()
def candidates(connector: CafConvocatoriasConnector) -> list[OpportunityCandidate]:
    return connector.parse_html(LISTING_HTML, BASE_URL)


def _by_url(cands: list[OpportunityCandidate], needle: str) -> OpportunityCandidate:
    for cand in cands:
        if needle in cand.official_url:
            return cand
    raise AssertionError(f"no candidate for {needle}: {[c.official_url for c in cands]}")


# ── (a) convocatoria con cierre ───────────────────────────────────────────


def test_parse_keeps_real_close_date(candidates: list[OpportunityCandidate]) -> None:
    """ "Cierre: 18 octubre 2026" (tarjeta real) → close_date 2026-10-18."""
    cand = _by_url(candidates, "laboratorio-caf-de-inclusion-financiera-2026")
    assert cand.title == "Laboratorio CAF de Inclusión Financiera 2026"
    assert cand.close_date is not None
    assert cand.close_date.date() == date(2026, 10, 18)


def test_parse_reset_turismo_close_date(candidates: list[OpportunityCandidate]) -> None:
    """Caso del pedido: RE-SET turismo, cierre 21 nov 2026 23:59 UTC-5."""
    cand = _by_url(candidates, "re-set-y-restaura-la-biodiversidad")
    assert cand.official_url == RESET_URL
    assert cand.close_date is not None
    assert cand.close_date.date() == date(2026, 11, 21)
    assert CLOSE_DATE_UNKNOWN_TOPIC not in cand.topics


def test_close_date_is_none_when_page_publishes_no_date(connector) -> None:
    """Sin fecha en la tarjeta no se inventa nada: None + marca explícita."""
    html = """
    <html><body><main>
      <article class="card">
        <a href="/es/trabaja-con-nosotros/convocatorias/convocatoria-sin-fecha-publicada/">
          <img src="/media/x.jpg" alt=""></a>
        <h3 class="card__title"><a href="/es/trabaja-con-nosotros/convocatorias/convocatoria-sin-fecha-publicada/">Convocatoria sin fecha publicada</a></h3>
        <p class="p-body-m"><strong>Cierre:</strong> hasta agotar cupos</p>
      </article>
    </main></body></html>
    """
    cands = connector.parse_html(html, BASE_URL)
    assert len(cands) == 1
    assert cands[0].close_date is None
    assert CLOSE_DATE_UNKNOWN_TOPIC in cands[0].topics
    assert "desconocido" in cands[0].summary.lower()


# ── (b) ruido de navegación descartado ────────────────────────────────────


def test_navigation_noise_is_discarded(candidates: list[OpportunityCandidate]) -> None:
    """Menú, paginación y pie no producen candidatos: solo las 4 tarjetas."""
    assert len(candidates) == 4, [c.official_url for c in candidates]
    for cand in candidates:
        assert "/es/trabaja-con-nosotros/convocatorias/" in cand.official_url
        assert "/empleo/" not in cand.official_url
        assert "/licitaciones/" not in cand.official_url
        assert "?page=" not in cand.official_url
        assert cand.official_url.rstrip("/") != BASE_URL.rstrip("/")
    titles = {cand.title for cand in candidates}
    for noise in ("Inicio", "Empleo", "Licitaciones", "Actualidad", "Siguiente"):
        assert noise not in titles


def test_challenge_page_yields_no_candidates(connector) -> None:
    """Imperva/Incapsula devuelve un shell JS: 0 candidatos, nunca basura."""
    shell = (
        '<html><head><META NAME="robots" CONTENT="noindex,nofollow">'
        '<script src="/_Incapsula_Resource?SWJIYLWA=1"></script></head><body></body></html>'
    )
    assert is_challenge_page(shell) is True
    assert connector.parse_html(shell, BASE_URL) == []


def test_injected_waf_script_is_not_a_challenge(connector) -> None:
    """El WAF inyecta su script en la página REAL: marcador + tarjetas ≠ challenge.

    Medido en producción: el listado real (77-87 KB) contiene
    `_Incapsula_Resource` y aun así trae las convocatorias. Rechazar por marcador
    descartaba la página buena y dejaba la fuente en 0 candidatos.
    """
    served = LISTING_HTML.replace(
        "</head>",
        '<script src="/_Incapsula_Resource?SWJIYLWA=1"></script></head>',
        1,
    )
    assert "_Incapsula_Resource" in served
    assert is_challenge_page(served) is False
    assert len(connector.parse_html(served, BASE_URL)) == 4


# ── (c) official_url absoluta ─────────────────────────────────────────────


def test_official_url_is_absolute(candidates: list[OpportunityCandidate]) -> None:
    assert candidates
    for cand in candidates:
        assert cand.official_url.startswith(
            "https://www.caf.com/es/trabaja-con-nosotros/convocatorias/"
        )
        assert cand.official_url.endswith("/")
        assert cand.external_id and cand.external_id in cand.official_url


# ── registro, protocolo y validate ───────────────────────────────────────


def test_connector_is_registered() -> None:
    assert isinstance(get_connector(SOURCE_KEY), CafConvocatoriasConnector)


@pytest.mark.asyncio
async def test_parse_async_protocol(connector) -> None:
    raw = RawSourceResult(
        source_key=SOURCE_KEY, url=BASE_URL, content=LISTING_HTML, content_type="text/html"
    )
    cands = await connector.parse(raw)
    assert len(cands) == 4


@pytest.mark.asyncio
async def test_validate(connector) -> None:
    good = OpportunityCandidate(
        title="Laboratorio CAF de Inclusión Financiera 2026",
        entity="CAF",
        country="América Latina",
        official_url="https://www.caf.com/es/trabaja-con-nosotros/convocatorias/laboratorio-caf-de-inclusion-financiera-2026/",
    )
    assert (await connector.validate(good)).ok is True

    off_domain = OpportunityCandidate(
        title="Otra cosa",
        entity="CAF",
        country="América Latina",
        official_url="https://example.com/es/trabaja-con-nosotros/convocatorias/algo/",
    )
    res = await connector.validate(off_domain)
    assert res.ok is False and "detail page" in res.reason

    listing = OpportunityCandidate(
        title="Listado de convocatorias",
        entity="CAF",
        country="América Latina",
        official_url=BASE_URL,
    )
    res = await connector.validate(listing)
    assert res.ok is False and "detail page" in res.reason


# ── alta en el catálogo (seed) ───────────────────────────────────────────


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


def test_seed_entry() -> None:
    definition = _seed_definitions_by_key()[SOURCE_KEY]
    assert definition["name"] == "CAF Convocatorias"
    assert definition["base_url"] == BASE_URL
    assert definition["region"] == "LatAm"
    assert definition["source_type"] == "html"
    assert definition["scraping_frequency"] == "daily"
    assert definition["allowed_domains"] == ["caf.com", "www.caf.com"]
    assert set(definition["category"]) == {"convocatorias", "desarrollo", "turismo"}
    # Habilitada tras verificar el fetch en vivo (2026-11-16: 12 candidatos,
    # 12 con close_date). Si el acceso vuelve a bloquearse, apagarla acá y en
    # seed.py, no silenciar el fallo.
    assert definition["enabled"] is True


# ── fetch render-first (TLS incompleto + Imperva) y fallback httpx ─────────

# Shell que sirve Imperva/Incapsula en lugar del listado (~200 bytes).
CHALLENGE_SHELL = (
    '<html><head><META NAME="robots" CONTENT="noindex,nofollow">'
    '<script src="/_Incapsula_Resource?SWJIYLWA=1"></script></head>'
    "<body></body></html>"
)


@pytest.mark.asyncio
async def test_fetch_renders_first_with_cert_errors_ignored(monkeypatch) -> None:
    """Render-first: Chromium que ignora el certificado y espera al DOM final."""
    captured: dict = {}

    async def fake_render(url, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        return BASE_URL, LISTING_HTML, "text/html"

    async def forbidden_httpx(url, **kwargs):
        raise AssertionError("render-first: httpx must not be reached")

    monkeypatch.setattr("app.connectors.caf.render_page_html", fake_render)
    monkeypatch.setattr("app.connectors.caf.fetch_httpx_text", forbidden_httpx)

    connector = CafConvocatoriasConnector()
    raw = await connector.fetch()

    assert captured["url"] == BASE_URL
    kwargs = captured["kwargs"]
    assert kwargs["ignore_https_errors"] is True
    ready = kwargs["content_ready"]
    assert ready(CHALLENGE_SHELL) is False  # challenge → seguir esperando
    assert ready(LISTING_HTML) is True  # listado real → parar
    assert raw.content_type == "text/html"
    assert len(await connector.parse(raw)) == 4


@pytest.mark.asyncio
async def test_fetch_falls_back_to_httpx_when_browser_unavailable(monkeypatch) -> None:
    """Sin navegador (CI) o render fallido → path httpx de siempre, sin red."""
    seen: list[str] = []

    async def unavailable_render(url, **kwargs):
        raise RuntimeError("Playwright/Chromium not available: Executable doesn't exist")

    async def fake_httpx(url, **kwargs):
        seen.append(url)
        return BASE_URL, LISTING_HTML, "text/html"

    monkeypatch.setattr("app.connectors.caf.render_page_html", unavailable_render)
    monkeypatch.setattr("app.connectors.caf.fetch_httpx_text", fake_httpx)

    connector = CafConvocatoriasConnector()
    raw = await connector.fetch()

    assert seen == [BASE_URL]
    assert raw.source_key == SOURCE_KEY
    assert raw.url == BASE_URL
    assert len(await connector.parse(raw)) == 4


@pytest.mark.asyncio
async def test_fetch_fallback_keeps_challenge_degrading_to_empty(monkeypatch) -> None:
    """Si el fallback httpx recibe el challenge: 0 candidatos, nunca basura."""

    async def unavailable_render(url, **kwargs):
        raise RuntimeError("Playwright/Chromium not available")

    async def challenge_httpx(url, **kwargs):
        return BASE_URL, CHALLENGE_SHELL, "text/html"

    monkeypatch.setattr("app.connectors.caf.render_page_html", unavailable_render)
    monkeypatch.setattr("app.connectors.caf.fetch_httpx_text", challenge_httpx)

    connector = CafConvocatoriasConnector()
    raw = await connector.fetch()
    assert is_challenge_page(raw.content) is True
    assert await connector.parse(raw) == []


# ── render_page_html: knobs opt-in, default intacto ───────────────────────


class _FakePage:
    """DOM que evoluciona igual que el challenge: shell → … → listado real."""

    def __init__(self, contents: list[str], url: str) -> None:
        self._contents = contents
        self.url = url
        self.content_calls = 0
        self.wait_timeouts: list[int] = []

    async def route(self, *_args, **_kwargs) -> None:  # noqa: D401 - fake
        return None

    async def goto(self, *_args, **_kwargs) -> None:
        return None

    async def wait_for_selector(self, *_args, **_kwargs) -> None:
        return None

    async def wait_for_timeout(self, ms: int) -> None:
        self.wait_timeouts.append(ms)

    async def content(self) -> str:
        index = min(self.content_calls, len(self._contents) - 1)
        self.content_calls += 1
        return self._contents[index]


class _FakeBrowser:
    def __init__(self, page: _FakePage) -> None:
        self._page = page
        self.context_options: dict = {}
        self.closed = False

    async def new_page(self, **kwargs):
        self.context_options = kwargs
        return self._page

    async def close(self) -> None:
        self.closed = True


class _FakeChromium:
    def __init__(self, browser: _FakeBrowser) -> None:
        self._browser = browser

    async def launch(self, **_kwargs):
        return self._browser


class _FakePlaywrightManager:
    def __init__(self, chromium: _FakeChromium) -> None:
        self.chromium = chromium

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc) -> None:
        return None


def _install_fake_playwright(monkeypatch, contents: list[str]) -> tuple[_FakePage, _FakeBrowser]:
    page = _FakePage(list(contents), BASE_URL)
    browser = _FakeBrowser(page)
    fake_api = types.SimpleNamespace(
        async_playwright=lambda: _FakePlaywrightManager(_FakeChromium(browser))
    )
    fake_parent = sys.modules.get("playwright") or types.SimpleNamespace()
    fake_parent.async_api = fake_api  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "playwright", fake_parent)
    monkeypatch.setitem(sys.modules, "playwright.async_api", fake_api)

    class _Budget:
        def acquire(self, _kind: str) -> bool:
            return True

        def release(self, _kind: str) -> None:
            return None

    monkeypatch.setattr(connectors_common, "_get_budget", lambda: _Budget())
    # Sin DNS: el guard de host privado no es lo que se prueba aquí.
    monkeypatch.setattr(connectors_common, "_is_private_host", lambda _host: False)
    return page, browser


@pytest.mark.asyncio
async def test_render_page_html_defaults_unchanged(monkeypatch) -> None:
    """Sin los knobs nuevos: una sola lectura y certificados verificados."""
    page, browser = _install_fake_playwright(monkeypatch, [LISTING_HTML])

    final_url, content, content_type = await connectors_common.render_page_html(BASE_URL)

    assert (final_url, content, content_type) == (BASE_URL, LISTING_HTML, "text/html")
    assert page.content_calls == 1
    assert browser.context_options["ignore_https_errors"] is False
    # Solo el post-wait por defecto (post_wait_ms=500): sin sondeo extra.
    assert page.wait_timeouts == [500]


@pytest.mark.asyncio
async def test_render_page_html_polls_until_content_ready(monkeypatch) -> None:
    """`content_ready` espera a que el challenge se reemplace por el listado."""
    page, browser = _install_fake_playwright(
        monkeypatch, [CHALLENGE_SHELL, CHALLENGE_SHELL, LISTING_HTML]
    )

    _, content, _ = await connectors_common.render_page_html(
        BASE_URL,
        post_wait_ms=0,
        ignore_https_errors=True,
        content_ready=lambda dom: not is_challenge_page(dom),
        content_ready_timeout_ms=5000,
        content_ready_poll_ms=10,
    )

    assert content == LISTING_HTML
    assert page.content_calls >= 3
    assert page.wait_timeouts == [10, 10]
    assert browser.context_options["ignore_https_errors"] is True
