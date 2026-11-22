"""AfDB (African Development Bank) current solicitations connector.

Fuente: ``https://www.afdb.org/en/about-us/corporate-procurement/procurement-notices/current-solicitations``
— vista Drupal (``view-corporate-procurement``) con 18 solicitudes por página y
paginador ``?page=N`` ("Displaying 1 - 18 of 805"). No hay RSS ni API
documentada para este listado, así que se parsea el HTML (lo sirve el propio
sitio, no un widget de terceros).

Contrato verificado (render + DOM real, 2026-11-16)
--------------------------------------------------
Cada aviso es una tarjeta con cuatro campos, en este orden:

- ``.views-field-title a`` → título y enlace de detalle relativo
  (``/en/corporate-procurement/<slug>-<id>``).
- ``.views-field-field-procurement-reference .field-content`` → referencia
  (``ADB/RFP/TCGS/2026/0243``).
- ``.views-field-field-procurement-pub-date`` → fecha de publicación, con
  ``<span property="dc:date" content="2026-11-04T13:45:00+00:00">04-Nov-2026</span>``.
- ``.views-field-field-procurement-end-date`` → fecha límite, mismo patrón
  (``content="2026-12-01T17:00:00+00:00"`` / ``01-Dec-2026``).

La tarjeta **no** publica país: el país sólo existe como faceta del buscador,
así que ``country`` queda en ``Africa`` (descriptor regional, igual que otros
conectores regionales del repo) y no se inventa un país por aviso.

Acceso y política: ``robots.txt`` es legible con navegador (HTTP plano recibe
403 Cloudflare) y **no** prohíbe ``/en/about-us/…`` ni ``/en/corporate-procurement/…``
(sólo ``/includes/``, ``/misc/``, ``/modules/``, ``/scripts/``, ``/themes/``,
``/admin/``, ``/search/``, ``/user/…``, ``/cdn-cgi/`` y los txt de instalación).
Declara ``Crawl-delay: 10`` para ``User-agent: *``: el conector hace **una**
petición por corrida y la fuente corre a cadencia diaria, así que el delay se
respeta por diseño (``scraper/domain_budget.py`` no tiene entrada para
``afdb.org``; agregarla requiere tocar un archivo fuera del alcance de esta
tarea, queda anotado como riesgo).

Playwright es obligatorio (Cloudflare 403 al HTTP plano), con fallback a httpx
para que CI no dependa de Chromium: ese fallback degrada a ``[]`` con log,
nunca a candidatos basura. Anti-bot por detección estructural (marcador **y**
cero enlaces de detalle), no por marcador solo — aprendizaje de CAF
(``caf.py``).
"""

from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import urljoin, urlparse

import structlog
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import (
    BROWSER_UA,
    FETCH_ENGINE_CURL_CFFI,
    FETCH_ENGINE_HTTPX,
    clean_text,
    extract_close_date,
    extract_open_date,
    fetch_httpx_text,
    render_page_html,
    resolve_fetch_engine,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "afdb-current-solicitations"
BASE_URL = (
    "https://www.afdb.org/en/about-us/corporate-procurement/"
    "procurement-notices/current-solicitations"
)
ENTITY = "African Development Bank"
COUNTRY = "Africa"
ALLOWED_DOMAINS = ("afdb.org", "www.afdb.org")
CATEGORIES = ["procurement", "tenders", "development-bank"]

VIEW_SELECTOR = ".view-corporate-procurement"
TITLE_FIELD_SELECTOR = f"{VIEW_SELECTOR} .views-field-title"
REFERENCE_SELECTOR = '[class*="views-field-field-procurement-reference"] .field-content'
PUB_DATE_SELECTOR = '[class*="views-field-field-procurement-pub-date"] [property="dc:date"]'
END_DATE_SELECTOR = '[class*="views-field-field-procurement-end-date"] [property="dc:date"]'

# Ficha de solicitud: /en/corporate-procurement/<slug>[<subpath>]. Quedan fuera el
# propio listado (/en/about-us/corporate-procurement/…), la paginación y las
# secciones hermanas, que no comparten el path. El slug puede traer subpath:
# hay fichas reales con forma «…/supply-delivery-…/ndr/ids-…-96761» (2 de 18 en
# la página 1 del 2026-11-16), así que se acepta cualquier subpath bajo el
# prefijo y se exige que no sea el prefijo solo.
DETAIL_PATH_RE = re.compile(r"^/en/corporate-procurement/.+")

CHALLENGE_MARKERS = (
    "just a moment",
    "attention required",
    "cf-browser-verification",
    "challenge-platform",
    "_incapsula_resource",
    "incap_ses_",
    "captcha-delivery",
)

MAX_CANDIDATES = 20

# Render-first (opt-in por conector): Cloudflare bloquea HTTP plano.
RENDER_WAIT_SELECTOR = TITLE_FIELD_SELECTOR
RENDER_WAIT_SELECTOR_TIMEOUT_MS = 20000
RENDER_CONTENT_READY_TIMEOUT_MS = 15000
RENDER_POST_WAIT_MS = 1000
RENDER_NAV_TIMEOUT_MS = 45000


def is_detail_url(url: str) -> bool:
    """True when *url* is an AfDB solicitation detail page."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return bool(DETAIL_PATH_RE.match(parsed.path))


def _has_detail_link(content: str) -> bool:
    """True when *content* carries at least one solicitation detail link."""
    for anchor in HTMLParser(content or "").css("a[href]"):
        href = (anchor.attributes.get("href") or "").strip()
        if not href or href.startswith(("#", "mailto:", "javascript:")):
            continue
        path = urlparse(href).path if href.startswith("http") else href.split("?")[0]
        if DETAIL_PATH_RE.match(path):
            return True
    return False


def is_challenge_page(content: str) -> bool:
    """True when *content* is an anti-bot shell, not the listing.

    Structural: marker **and** no detail link. A marker alone proves nothing
    (WAF scripts are injected into good pages as well).
    """
    text = content or ""
    lowered = text.lower()
    if not any(marker in lowered for marker in CHALLENGE_MARKERS):
        return False
    return not _has_detail_link(text)


def solicitation_rows(html: str) -> int:
    """Number of solicitation cards present (0 for shell/not hydrated)."""
    if not (html or "").strip():
        return 0
    return len(HTMLParser(html).css(TITLE_FIELD_SELECTOR))


def slug_of(url: str) -> str:
    return urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]


def _node_text(node) -> str:
    return clean_text(node.text()) if node is not None else ""


_MONTH_ABBREV_RE = re.compile(r"(\d{1,2})[-\s]([A-Za-z]{3})[a-z]*[-\s](\d{4})", re.IGNORECASE)
_MONTHS = (
    "jan",
    "feb",
    "mar",
    "apr",
    "may",
    "jun",
    "jul",
    "aug",
    "sep",
    "oct",
    "nov",
    "dec",
)


def parse_month_abbrev_date(text: str | None) -> datetime | None:
    """Parse the ``01-Dec-2026`` token the Drupal view renders (locale-free)."""
    match = _MONTH_ABBREV_RE.search(clean_text(text))
    if not match:
        return None
    short = match.group(2).lower()[:3]
    if short not in _MONTHS:
        return None
    try:
        return datetime(int(match.group(3)), _MONTHS.index(short) + 1, int(match.group(1)))
    except ValueError:
        return None


def dc_date(node) -> datetime | None:
    """Parse the machine-readable ``content`` of a ``dc:date`` span."""
    if node is None:
        return None
    raw = (node.attributes.get("content") or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    # El candidate guarda fecha naive (mismo criterio que extract_close_date).
    return datetime(parsed.year, parsed.month, parsed.day)


def _row_container(node):
    """Closest card container (the ``col-*`` div wrapping the fields)."""
    current = node
    for _ in range(4):
        current = current.parent if current is not None else None
        if current is None:
            return None
        classes = current.attributes.get("class") or ""
        if "col-xs-12" in classes or "col-md-4" in classes:
            return current
    return None


def _field_date(container, selector: str, fallback_text: str) -> datetime | None:
    """Prefer the machine-readable ``dc:date``, then the shared text helpers."""
    node = container.css_first(selector) if container is not None else None
    machine = dc_date(node)
    if machine is not None:
        return machine
    return (
        extract_close_date(fallback_text)
        or extract_open_date(fallback_text)
        or parse_month_abbrev_date(fallback_text)
    )


@register(SOURCE_KEY)
class AfdbCurrentSolicitationsConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL
    # curl_cffi: Cloudflare responde 403 al httpx plano; medido 2026-11-21, 18
    # candidatos con fechas vía curl_cffi, sin necesitar slot de Playwright.
    FETCH_ENGINE = FETCH_ENGINE_CURL_CFFI

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows;
        # connector_config is the one exception: it can override the engine.
        self.base_url = base_url or BASE_URL
        self.connector_config = kwargs.get("connector_config") or {}
        self._fetch_engine, self._curl_impersonate = resolve_fetch_engine(
            self.connector_config, default_engine=self.FETCH_ENGINE
        )

    async def fetch(self) -> RawSourceResult:
        cffi_attempted = self._fetch_engine == FETCH_ENGINE_CURL_CFFI
        if cffi_attempted:
            # curl_cffi primero: Cloudflare acepta el fingerprint de navegador y
            # no hace falta el slot (único) de Playwright.
            static = await self._fetch_static()
            if static is not None:
                return static
        rendered = await self._fetch_rendered()
        if rendered is not None:
            return rendered
        if not cffi_attempted:
            # Fallback sin navegador (CI). Cloudflare responde 403 al HTTP plano:
            # se degrada a contenido vacío (``parse`` → []) con log.
            static = await self._fetch_static()
            if static is not None:
                return static
        logger.warning(
            "afdb_current_solicitations_degraded",
            url=self.base_url,
            engine=self._fetch_engine,
        )
        return RawSourceResult(
            source_key=self.source_key,
            url=self.base_url,
            content="",
            content_type="text/html",
            metadata={"degraded": "httpx"},
        )

    async def _fetch_static(self) -> RawSourceResult | None:
        """Static path (no browser). ``None`` means "transport failed": degrade."""
        try:
            final_url, content, content_type = await fetch_httpx_text(
                self.base_url,
                headers={"User-Agent": BROWSER_UA},
                fallback_content_type="text/html",
                timeout_seconds=30,
                retries=1,
                playwright_fallback=False,
                engine=self._fetch_engine,
                impersonate=self._curl_impersonate,
            )
        except Exception as exc:
            logger.warning("afdb_current_solicitations_http_unavailable", error=str(exc))
            return None
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=content,
            content_type=content_type,
            # Con motor httpx este camino sigue siendo el fallback degradado de
            # siempre (Cloudflare 403 → shell raro); con curl_cffi es la vía
            # principal y sólo se anota el motor usado.
            metadata={"degraded": "httpx"}
            if self._fetch_engine == FETCH_ENGINE_HTTPX
            else {"fetch_engine": self._fetch_engine},
        )

    async def _fetch_rendered(self) -> RawSourceResult | None:
        """Render path. ``None`` means "no browser": use the httpx path."""
        try:
            final_url, content, content_type = await render_page_html(
                self.base_url,
                wait_until="domcontentloaded",
                timeout_ms=RENDER_NAV_TIMEOUT_MS,
                wait_selector=RENDER_WAIT_SELECTOR,
                wait_selector_timeout_ms=RENDER_WAIT_SELECTOR_TIMEOUT_MS,
                post_wait_ms=RENDER_POST_WAIT_MS,
                user_agent=BROWSER_UA,
                content_ready=lambda html: solicitation_rows(html) > 0,
                content_ready_timeout_ms=RENDER_CONTENT_READY_TIMEOUT_MS,
            )
        except Exception as exc:
            logger.warning(
                "afdb_current_solicitations_render_unavailable",
                url=self.base_url,
                error=str(exc),
            )
            return None
        if not content:
            return None
        if solicitation_rows(content) == 0:
            logger.warning("afdb_current_solicitations_no_rows_rendered", url=final_url)
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=content,
            content_type=content_type,
            metadata={"render": True},
        )

    def parse_html(self, html: str, page_url: str) -> list[OpportunityCandidate]:
        """Parse sincrónico y testeable del listado (sin red)."""
        if is_challenge_page(html):
            logger.warning("afdb_current_solicitations_challenge_page", url=page_url)
            return []
        tree = HTMLParser(html)
        candidates: list[OpportunityCandidate] = []
        seen: set[str] = set()
        discarded = 0
        for field in tree.css(TITLE_FIELD_SELECTOR):
            anchor = field.css_first("a[href]")
            if anchor is None:
                discarded += 1
                continue
            href = (anchor.attributes.get("href") or "").strip()
            if not href:
                discarded += 1
                continue
            official_url = urljoin(page_url, href)
            if not is_detail_url(official_url):
                discarded += 1
                continue
            title = _node_text(anchor)
            if len(title) < 8:
                discarded += 1
                continue
            if official_url in seen:
                continue
            seen.add(official_url)
            container = _row_container(field)
            row_text = _node_text(container)
            reference = (
                _node_text(container.css_first(REFERENCE_SELECTOR)) if container is not None else ""
            )
            close_date = _field_date(container, END_DATE_SELECTOR, row_text)
            open_date = _field_date(container, PUB_DATE_SELECTOR, row_text)
            topics = [SOURCE_KEY] + ([reference] if reference else [])
            summary = reference or title
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=ENTITY,
                    country=COUNTRY,
                    official_url=official_url,
                    language="en",
                    summary=summary[:700],
                    categories=list(CATEGORIES),
                    topics=topics,
                    raw_text=(row_text or title)[:2500],
                    confidence_score=0.8,
                    open_date=open_date,
                    close_date=close_date,
                    external_id=slug_of(official_url),
                )
            )
            if len(candidates) >= MAX_CANDIDATES:
                break
        if not candidates:
            logger.warning("afdb_current_solicitations_no_candidates", url=page_url)
        elif discarded:
            logger.info("afdb_current_solicitations_rows_discarded", count=discarded)
        return thin_fill_candidates(candidates)

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_html(raw.content, raw.url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not an AfDB solicitation detail page")
        return ValidationResult(ok=True)
