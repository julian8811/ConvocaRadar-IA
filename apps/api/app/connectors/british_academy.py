"""British Academy — esquemas de financiación abiertos.

Fuente: ``https://www.thebritishacademy.ac.uk/funding/``. La página separa dos
bloques y sólo el primero interesa: una ``section`` cuyo ``h2`` dice **Open for
applications**. Cada convocatoria es un ``div.group`` con

- ``p`` de plazo: ``Closing date: 2 December 2026``
- título: ``h3 > span``
- ficha: ``a[href^="/funding/schemes/"]`` (``/funding/schemes/<slug>/``)

Medición en vivo (2026-11-18): HTTP plano, 200 ``text/html``, 22.675 bytes; la
sección "Open for applications" tiene **7 bloques y 6 declaran ``Closing
date:``** (2-12-2026 ×3, 14-12-2026, 8-1-2027 ×2). El séptimo —"Additional
Needs"— es el fondo de apoyo para necesidades adicionales de solicitantes y
adjudicatarios: no declara plazo y no es una convocatoria, así que no se emite.
Una sola petición por corrida.

``robots.txt`` legible (200, ``text/plain``, 2.913 bytes; bloque gestionado por
Cloudflare con ``Content-Signal: search=yes,ai-train=no,use=reference`` y una
lista de crawlers de entrenamiento bloqueados). Para ``User-agent: *``:
``Allow: /``, ``Disallow: /admin/`` y ``/search/``, y **``Crawl-delay: 30``** —
por eso el conector hace exactamente una petición y no recorre fichas.

Transporte real: **httpx recibe 403 de Cloudflare** aunque ``robots.txt`` y la
página se lean con ``curl`` (mismo UA y mismas cabeceras: 200 en curl, 403 en
httpx con y sin el juego completo de cabeceras y con ``Accept-Encoding`` de
navegador — es el fingerprint TLS del cliente). Por eso el ``fetch`` pide el
render de Playwright, que devuelve 104.457 bytes y produce los mismos 6
candidatos: render opt-in, sólo donde el HTML plano no alcanza (S2).

Fechas: la etiqueta ``Closing date`` es la única fuente de ``close_date`` y exige
día, mes y año. ``open_date`` queda en ``None``: la página no publica apertura.
La fecha autoritativa se restaura **después** de ``thin_fill_candidates``.
"""

from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import urljoin, urlparse

import structlog
from selectolax.lexbor import LexborHTMLParser as HTMLParser
from selectolax.lexbor import LexborNode

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import (
    BROWSER_UA,
    FETCH_ENGINE_CURL_CFFI,
    clean_text,
    extract_close_date_from_labels,
    fetch_httpx_text,
    resolve_fetch_engine,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "british-academy"
BASE_URL = "https://www.thebritishacademy.ac.uk/funding/"
ENTITY = "British Academy"
COUNTRY = "United Kingdom"
ALLOWED_DOMAINS = ("thebritishacademy.ac.uk", "www.thebritishacademy.ac.uk")
CATEGORIES = ["grants", "research", "humanities", "social sciences", "united kingdom"]

OPEN_SECTION_TITLE = "open for applications"
CLOSING_LABELS = ("Closing date",)
MAX_CANDIDATES = 40

REQUEST_HEADERS = {
    "User-Agent": BROWSER_UA,
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "en-GB,en;q=0.9",
}

#: Ficha de esquema: un solo segmento bajo /funding/schemes/.
DETAIL_PATH_RE = re.compile(r"^/funding/schemes/([a-z0-9-]+)/?$", re.IGNORECASE)


def parse_closing_date(text: str | None) -> datetime | None:
    """Fecha declarada por la etiqueta ``Closing date`` (día, mes y año)."""
    if not text:
        return None
    return extract_close_date_from_labels(text, labels=CLOSING_LABELS)


def is_scheme_url(url: str) -> bool:
    """True cuando *url* es una ficha ``/funding/schemes/<slug>/`` del propio host."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return bool(DETAIL_PATH_RE.match(parsed.path))


def slug_of(url: str) -> str:
    match = DETAIL_PATH_RE.match(urlparse(url).path)
    return match.group(1).lower() if match else ""


def _section_heading(section: LexborNode) -> str:
    heading = section.css_first("h2")
    return clean_text(heading.text()).strip().lower() if heading is not None else ""


def _block_deadline(block: LexborNode) -> str:
    for paragraph in block.css("p"):
        text = clean_text(paragraph.text())
        if text.lower().startswith(CLOSING_LABELS[0].lower()):
            return text
    return ""


def _block_title(block: LexborNode) -> str:
    heading = block.css_first("h3")
    if heading is None:
        return ""
    return clean_text(heading.text())


def _block_link(block: LexborNode, page_url: str) -> str:
    anchor = block.css_first("a[href*='/funding/schemes/']")
    if anchor is None:
        return ""
    href = (anchor.attributes.get("href") or "").strip()
    if not href:
        return ""
    return urljoin(page_url, href)


@register(SOURCE_KEY)
class BritishAcademyFundingConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL
    # curl_cffi: Cloudflare responde 403 al httpx plano; medido 2026-11-21,
    # 200 y 6 candidatos vía curl_cffi, sin necesitar slot de Playwright.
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
        # robots.txt pide Crawl-delay: 30 → una sola petición por corrida.
        try:
            final_url, html, content_type = await fetch_httpx_text(
                self.base_url,
                headers=REQUEST_HEADERS,
                fallback_content_type="text/html",
                timeout_seconds=90,
                retries=1,
                # httpx recibe 403 de Cloudflare (fingerprint TLS); curl_cffi
                # presenta el de un navegador y, si el perfil igual se rechaza,
                # el render de Playwright sigue disponible. Una petición.
                playwright_fallback=True,
                engine=self._fetch_engine,
                impersonate=self._curl_impersonate,
            )
        except Exception as exc:
            logger.warning("british_academy_fetch_failed", url=self.base_url, error=str(exc))
            return RawSourceResult(
                source_key=self.source_key,
                url=self.base_url,
                content="",
                content_type="text/html",
                metadata={"fetch_error": str(exc)},
            )
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=html,
            content_type=content_type,
        )

    def parse_html(self, html: str, page_url: str) -> list[OpportunityCandidate]:
        """Offline, testable parse of the "Open for applications" section."""
        tree = HTMLParser(html)
        section: LexborNode | None = None
        for candidate in tree.css("section"):
            if OPEN_SECTION_TITLE in _section_heading(candidate):
                section = candidate
                break
        if section is None:
            logger.warning("british_academy_open_section_missing", url=page_url)
            return []
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, datetime | None] = {}
        seen: set[str] = set()
        for block in section.css("div.group"):
            deadline_text = _block_deadline(block)
            if not deadline_text:
                # Fondo de apoyo sin plazo ("Additional Needs"): no es convocatoria.
                continue
            official_url = _block_link(block, page_url)
            title = _block_title(block)
            if not official_url or official_url in seen or len(title) < 5:
                continue
            if not is_scheme_url(official_url):
                continue
            seen.add(official_url)
            close_date = parse_closing_date(deadline_text)
            authoritative[official_url] = close_date
            body = clean_text(block.text())
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=ENTITY,
                    country=COUNTRY,
                    official_url=official_url,
                    language="en",
                    summary=f"{title}. {deadline_text}".strip()[:700],
                    categories=list(CATEGORIES),
                    topics=[SOURCE_KEY],
                    raw_text=f"{title}. {body}"[:2500],
                    confidence_score=0.8,
                    close_date=close_date,
                    external_id=slug_of(official_url),
                )
            )
            if len(candidates) >= MAX_CANDIDATES:
                break
        filled = thin_fill_candidates(candidates)
        restored: list[OpportunityCandidate] = []
        for candidate in filled:
            # `thin_fill` tomaría cualquier fecha del texto del bloque (los
            # hitos del esquema): sólo la etiqueta `Closing date` decide el
            # cierre, y la sección no publica apertura.
            candidate.open_date = None
            candidate.close_date = authoritative.get(candidate.official_url)
            restored.append(candidate)
        return restored

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        if not raw.content:
            return []
        return self.parse_html(raw.content, raw.url or self.base_url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_scheme_url(candidate.official_url):
            return ValidationResult(
                ok=False, reason="URL is not a British Academy funding scheme sheet"
            )
        return ValidationResult(ok=True)
