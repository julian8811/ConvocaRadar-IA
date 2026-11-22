"""ADB (Asian Development Bank) business opportunities connector.

Fuente: ``https://www.adb.org/business/project-procurement/business-opportunities``.
Esa landing **no publica avisos**: sólo enlaza los dos buscadores que sí los
publican ("Latest Procurement Notices" → ``ss_fct_group:goods`` y "Latest
Consulting Opportunities" → ``ss_fct_group:consulting``). No hay RSS ni API
documentada: ``/projects/tenders/rss`` y ``/projects/tenders/csv`` existen pero
``robots.txt`` los prohíbe explícitamente, así que se usa el listado HTML.

Contrato verificado (render + captura de red, 2026-11-16)
---------------------------------------------------------
- ``GET /projects/tenders?searchstax[query]=*&searchstax[page]=1``
  ``&searchstax[order]=ds_date_closing desc&searchstax[facets][0]=or:ss_fct_group:goods``
  devuelve 12 avisos con ``Status: Active`` y ``Deadline`` real (p. ej.
  ``11 Jan 2027``). Es la URL que enlaza la página fuente, sin inventar params.
- Los resultados los pinta un widget React de SearchStax contra
  ``searchcloud-2-ap-southeast-1.searchstax.com`` (host de terceros, endpoint
  interno sin documentación) y **sólo se montan cuando el contenedor entra en
  viewport**: sin scroll no hay ni un bloque de resultado (medido: 0 bloques
  en 30 s). ``render_page_html`` no hace scroll, así que este conector queda
  con ``fetch`` verificado en 0 candidatos y la fuente se registra con
  ``enabled: False`` en ``seed.py`` (ver el comentario de esa entrada).

Acceso y política: HTTP plano recibe **403 Cloudflare** ("Just a moment...")
en todas las rutas, incluido ``/robots.txt``; con navegador real el
``robots.txt`` se lee (``200``) y **no** prohíbe ``/projects/tenders`` ni
``/business/…`` (sólo ``/projects/tenders/rss|csv``, ``/search/``, ``/admin/``,
``/user/…``, ``/core/``, ``/profiles/``). Playwright es obligatorio, con
fallback a httpx para que CI (sin navegador) no dependa de Chromium: ese
fallback degrada a ``[]`` con log, nunca a candidatos basura.

Anti-bot: detección estructural (marcador de challenge **y** cero enlaces de
detalle), nunca por marcador solo — el WAF puede inyectar su script en la
página buena (aprendizaje de CAF, ver ``caf.py``).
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
    FETCH_ENGINE_HTTPX,
    clean_text,
    extract_close_date,
    extract_open_date,
    fetch_httpx_text,
    render_page_html,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "adb-business-opportunities"
BASE_URL = "https://www.adb.org/business/project-procurement/business-opportunities"
# Listado real: la URL de "Latest Procurement Notices" de la página fuente.
LISTING_URL = (
    "https://www.adb.org/projects/tenders"
    "?searchstax%5Bquery%5D=%2A"
    "&searchstax%5Bpage%5D=1"
    "&searchstax%5Border%5D=ds_date_closing%20desc"
    "&searchstax%5Bfacets%5D%5B0%5D=or%3Ass_fct_group%3Agoods"
)
ENTITY = "Asian Development Bank"
DEFAULT_COUNTRY = "Asia and the Pacific"
ALLOWED_DOMAINS = ("adb.org", "www.adb.org")
CATEGORIES = ["procurement", "tenders", "development-bank"]

# Destinos de detalle observados: el IFB en PDF servido por ADB, o la pestaña
# de licitaciones del proyecto. Cualquier otra cosa (nav, facetas) no es aviso.
DETAIL_PATH_PREFIXES = ("/sites/default/files/tenders/", "/projects/")

RESULT_BLOCK_SELECTOR = ".searchstax-search-result.searchstax-tender-result"
RESULT_TITLE_SELECTOR = ".searchstax-search-result-title"

CHALLENGE_MARKERS = (
    "just a moment",
    "attention required",
    "cf-browser-verification",
    "challenge-platform",
    "_incapsula_resource",
    "incap_ses_",
    "captcha-delivery",
)

# "Not Available" es como el buscador marca un aviso sin deadline (contratos
# adjudicados); nunca es una fecha.
NO_DEADLINE_MARKERS = ("not available", "n/a", "-")

_MONTH_ABBREV_RE = re.compile(r"(\d{1,2})[-\s]([A-Za-z]{3})[a-z]*[-\s](\d{4})", re.IGNORECASE)
_PROJECT_NUMBER_RE = re.compile(r"^(\d{5}-\d{3}):")

MAX_CANDIDATES = 24

# Render-first (opt-in por conector). El widget de SearchStax necesita
# navegador: HTTP plano recibe el challenge de Cloudflare en todas las rutas.
RENDER_WAIT_SELECTOR = RESULT_BLOCK_SELECTOR
RENDER_WAIT_SELECTOR_TIMEOUT_MS = 25000
RENDER_CONTENT_READY_TIMEOUT_MS = 20000
RENDER_POST_WAIT_MS = 1000
RENDER_NAV_TIMEOUT_MS = 60000
# El widget sólo monta cuando su contenedor entra en viewport: sin scroll el
# fetch devuelve 0 bloques (medido). 12 pasos cubren el listado inicial.
RENDER_SCROLL_STEPS = 12
RENDER_SCROLL_WAIT_MS = 600


def _has_detail_link(content: str) -> bool:
    """True when *content* carries at least one ADB notice detail link."""
    tree = HTMLParser(content or "")
    for anchor in tree.css("a[href]"):
        href = (anchor.attributes.get("href") or "").strip()
        if not href or href.startswith(("#", "mailto:", "javascript:")):
            continue
        path = urlparse(href).path if href.startswith("http") else href.split("?")[0]
        if path.startswith(DETAIL_PATH_PREFIXES):
            return True
    return False


def is_challenge_page(content: str) -> bool:
    """True when *content* is an anti-bot shell, not the tender listing.

    Structural: marker **and** no detail link. A marker alone is not proof —
    WAFs inject their script into good pages too.
    """
    text = content or ""
    lowered = text.lower()
    if not any(marker in lowered for marker in CHALLENGE_MARKERS):
        return False
    return not _has_detail_link(text)


def result_blocks(html: str) -> int:
    """Number of rendered tender result blocks (0 = shell/not hydrated yet)."""
    if not (html or "").strip():
        return 0
    return len(HTMLParser(html).css(RESULT_BLOCK_SELECTOR))


def is_detail_url(url: str) -> bool:
    """True when *url* is an ADB tender detail destination."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return parsed.path.startswith(DETAIL_PATH_PREFIXES)


def parse_month_abbrev_date(text: str | None) -> datetime | None:
    """Parse an ``11 Jan 2027`` / ``16-Nov-2026`` token (locale-independent)."""
    match = _MONTH_ABBREV_RE.search(clean_text(text))
    if not match:
        return None
    months = {
        name: index
        for index, name in enumerate(
            (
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
            ),
            start=1,
        )
    }
    month = months.get(match.group(2).lower()[:3])
    if month is None:
        return None
    try:
        return datetime(int(match.group(3)), month, int(match.group(1)))
    except ValueError:
        return None


def _close_date(text: str) -> datetime | None:
    """Shared helper first, then the abbreviated-month token ADB serves."""
    lowered = clean_text(text).lower()
    if any(lowered.strip() == marker for marker in NO_DEADLINE_MARKERS):
        return None
    return extract_close_date(text) or parse_month_abbrev_date(text)


def _open_date(text: str) -> datetime | None:
    return extract_open_date(text) or parse_month_abbrev_date(text)


def _node_text(node) -> str:
    return clean_text(node.text()) if node is not None else ""


def label_values(block) -> dict[str, str]:
    """Map ``{label: value}`` from a result block's ``<strong>`` labels.

    The widget renders every field as
    ``<span class="searchstax-search-result-common"><strong>Label:</strong>…value…</span>``,
    so the label is read from ``<strong>`` and the value is the remainder.
    """
    values: dict[str, str] = {}
    for span in block.css("span.searchstax-search-result-common"):
        strong = span.css_first("strong")
        if strong is None:
            continue
        label = clean_text(strong.text()).rstrip(":").strip().lower()
        if not label:
            continue
        full = clean_text(span.text())
        strong_text = clean_text(strong.text())
        value = full[len(strong_text) :] if full.startswith(strong_text) else full
        values.setdefault(label, clean_text(value))
    return values


@register(SOURCE_KEY)
class AdbBusinessOpportunitiesConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL
    LISTING_URL = LISTING_URL
    # httpx/render, no curl_cffi: medido 2026-11-21, curl_cffi sí recibe la
    # página pero las filas las pinta un widget de SearchStax, así que
    # is_challenge_page()==True y result_blocks()==0. ADB sigue en render.
    FETCH_ENGINE = FETCH_ENGINE_HTTPX

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        rendered = await self._fetch_rendered()
        if rendered is not None:
            return rendered
        # Fallback: sin navegador (CI) o render fallido. Cloudflare devuelve
        # 403 al HTTP plano; se degrada a contenido vacío (``parse`` → []) en
        # lugar de tumbar la corrida entera.
        try:
            final_url, content, content_type = await fetch_httpx_text(
                self.LISTING_URL,
                headers={"User-Agent": BROWSER_UA},
                fallback_content_type="text/html",
                timeout_seconds=30,
                retries=1,
                playwright_fallback=False,
            )
        except Exception as exc:
            logger.warning("adb_business_opportunities_http_unavailable", error=str(exc))
            return RawSourceResult(
                source_key=self.source_key,
                url=self.base_url,
                content="",
                content_type="text/html",
                metadata={"degraded": "httpx"},
            )
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=content,
            content_type=content_type,
            metadata={"degraded": "httpx"},
        )

    async def _fetch_rendered(self) -> RawSourceResult | None:
        """Render path. ``None`` means "no browser": use the httpx path."""
        try:
            final_url, content, content_type = await render_page_html(
                self.LISTING_URL,
                wait_until="load",
                timeout_ms=RENDER_NAV_TIMEOUT_MS,
                wait_selector=RENDER_WAIT_SELECTOR,
                wait_selector_timeout_ms=RENDER_WAIT_SELECTOR_TIMEOUT_MS,
                post_wait_ms=RENDER_POST_WAIT_MS,
                user_agent=BROWSER_UA,
                content_ready=lambda html: result_blocks(html) > 0,
                content_ready_timeout_ms=RENDER_CONTENT_READY_TIMEOUT_MS,
                # El widget de SearchStax se monta recién cuando su contenedor
                # entra en viewport: sin scroll no hay ni un bloque de resultado.
                scroll_steps=RENDER_SCROLL_STEPS,
                scroll_wait_ms=RENDER_SCROLL_WAIT_MS,
            )
        except Exception as exc:
            logger.warning(
                "adb_business_opportunities_render_unavailable",
                url=self.LISTING_URL,
                error=str(exc),
            )
            return None
        if not content:
            return None
        if result_blocks(content) == 0:
            # Medido: el widget sólo monta al entrar en viewport y
            # render_page_html no hace scroll, así que el DOM llega sin
            # resultados. Se registra explícitamente, no se disimula.
            logger.warning("adb_business_opportunities_no_results_rendered", url=final_url)
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=content,
            content_type=content_type,
            metadata={"render": True},
        )

    def parse_html(self, html: str, page_url: str) -> list[OpportunityCandidate]:
        """Parse sincrónico y testeable del listado de licitaciones (sin red)."""
        if is_challenge_page(html):
            logger.warning("adb_business_opportunities_challenge_page", url=page_url)
            return []
        tree = HTMLParser(html)
        candidates: list[OpportunityCandidate] = []
        seen: set[str] = set()
        discarded = 0
        for block in tree.css(RESULT_BLOCK_SELECTOR):
            title_node = block.css_first(RESULT_TITLE_SELECTOR)
            if title_node is None:
                discarded += 1
                continue
            href = (title_node.attributes.get("href") or "").strip()
            official_url = urljoin(page_url, href) if href else ""
            if not official_url or not is_detail_url(official_url):
                discarded += 1
                continue
            title = _node_text(title_node)
            if len(title) < 8:
                discarded += 1
                continue
            fields = label_values(block)
            notice_type = fields.get("notice type", "")
            status = fields.get("status", "")
            if "award" in notice_type.lower() or status.lower() in {"awarded", "closed"}:
                # Contratos adjudicados y convocatorias cerradas conviven con
                # las abiertas en el mismo buscador: no son oportunidades.
                discarded += 1
                continue
            close_date = _close_date(fields.get("deadline", ""))
            if close_date is None:
                # Sin deadline publicado no hay convocatoria viva (verificado:
                # los adjudicados dicen "Deadline: Not Available").
                discarded += 1
                continue
            if official_url in seen:
                continue
            seen.add(official_url)
            project_number = _PROJECT_NUMBER_RE.match(title)
            approval = fields.get("approval number", "")
            country = fields.get("country/economy", "") or DEFAULT_COUNTRY
            sector = fields.get("sector", "")
            open_date = _open_date(fields.get("posting date", ""))
            topics = [SOURCE_KEY]
            for value in (project_number.group(1) if project_number else "", approval):
                if value and value not in topics:
                    topics.append(value)
            categories = [*CATEGORIES] + [value for value in (notice_type, sector) if value]
            summary_parts = [part for part in (notice_type, sector, country) if part]
            raw_text = " — ".join(
                part
                for part in (title, notice_type, sector, country, fields.get("deadline", ""))
                if part
            )
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=ENTITY,
                    country=country,
                    official_url=official_url,
                    language="en",
                    summary=" — ".join(summary_parts)[:700] or title,
                    categories=categories,
                    topics=topics,
                    raw_text=raw_text[:2500],
                    confidence_score=0.8,
                    open_date=open_date,
                    close_date=close_date,
                    external_id=(project_number.group(1) if project_number else None),
                )
            )
            if len(candidates) >= MAX_CANDIDATES:
                break
        if discarded:
            logger.info("adb_business_opportunities_rows_discarded", count=discarded)
        if not candidates:
            logger.warning("adb_business_opportunities_no_candidates", url=page_url)
        return thin_fill_candidates(candidates)

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_html(raw.content, raw.url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not an ADB tender detail page")
        return ValidationResult(ok=True)
