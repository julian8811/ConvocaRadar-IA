"""SNF — Swiss National Science Foundation, open calls.

Fuente: ``https://www.snf.ch/en/LlLsqrrZVo4EqWui/page/open-calls`` ("Open
calls"). El HTML servido por HTTP plano **no** trae las tarjetas: la lista la
monta el SPA y el documento plano son 194 KB de shell + JSON-LD sin ni un
``article``. Tras renderizar con Chromium aparecen 7 ``article.topic-teaser``,
cada una con ``p.topic-teaser__title`` (título), el enlace
``a.topic-teaser__link`` y ``p.topic-teaser__footer`` con el plazo.

Transporte (verificado en vivo, 2026-11-17): render-first con Chromium (7
tarjetas). ``fetch`` degrada a HTTP plano cuando no hay navegador (CI): en ese
caso ``parse`` devuelve ``[]``, nunca candidatos inventados. Se probaron antes
``/rss``, ``/feed``, ``/en/rss`` y ``/en/feed`` (404) y ``/api/sitemap`` (200,
4,7 MB, declarado en ``robots.txt``).

``robots.txt`` legible (200, 178 bytes): ``Allow: /`` con ``Disallow: /api``,
``/media-noindex`` y ``/SiteCollectionDocuments``; deja pasar
``/api/sitemap`` y ``/api/media``. La página de calls no está prohibida y **no**
se usa ningún endpoint ``/api``.

Fechas: los calls abiertos son en su mayoría *rolling* — el footer dice
``Submission deadline: Anytime`` (o ``No application necessary`` / ``Anytime (at
least 4 months in advance)``). Eso no es una fecha: el candidato sale con
``close_date=None`` y la marca ``close-date-unknown``. Cuando el footer publica
un día (``Submission deadline: 15 March 2027``) se pasa a ``extract_close_date``.
"""

from __future__ import annotations

from datetime import datetime
from urllib.parse import urljoin, urlparse

import structlog
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import (
    BROWSER_UA,
    clean_text,
    extract_close_date,
    fetch_httpx_text,
    render_page_html,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "snf-switzerland"
BASE_URL = "https://www.snf.ch/en/LlLsqrrZVo4EqWui/page/open-calls"
ENTITY = "Swiss National Science Foundation (SNSF)"
COUNTRY = "Switzerland"
ALLOWED_DOMAINS = ("snf.ch", "www.snf.ch")
CATEGORIES = ["grants", "research", "switzerland"]

# Página de un instrumento: /en/<id>/funding/… (el SPA usa ids opacos).
DETAIL_PATH_RE = r"^/en/[A-Za-z0-9]+/funding/.+"

RENDER_WAIT_SELECTOR = "article.topic-teaser"
RENDER_NAV_TIMEOUT_MS = 45000
RENDER_POST_WAIT_MS = 1200

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown — convocatoria de plazo continuo "
    '("Anytime"); verificar en la página oficial]'
)


def is_detail_url(url: str) -> bool:
    """True when *url* is an SNF funding-scheme page under /en/<id>/funding/."""
    import re

    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return bool(re.match(DETAIL_PATH_RE, parsed.path))


def is_shell(html: str) -> bool:
    """True when the document carries no rendered call card (SPA shell)."""
    return not HTMLParser(html or "").css("article.topic-teaser")


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit unknown-close mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


def slug_of(url: str) -> str:
    path = urlparse(url).path.rstrip("/")
    return path.rsplit("/", 1)[-1]


@register(SOURCE_KEY)
class SnfSwitzerlandConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        rendered = await self._fetch_rendered()
        if rendered is not None:
            return rendered
        # No browser (CI) or render failure: keep the plain-HTTP payload. parse
        # detects the shell and returns [] instead of garbage.
        final_url, content, content_type = await fetch_httpx_text(
            self.base_url,
            fallback_content_type="text/html",
            timeout_seconds=30,
            retries=1,
            playwright_fallback=False,
        )
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=content,
            content_type=content_type,
        )

    async def _fetch_rendered(self) -> RawSourceResult | None:
        """Render-first path. ``None`` means "no browser": use plain HTTP."""
        try:
            final_url, content, content_type = await render_page_html(
                self.base_url,
                wait_until="domcontentloaded",
                timeout_ms=RENDER_NAV_TIMEOUT_MS,
                wait_selector=RENDER_WAIT_SELECTOR,
                wait_selector_timeout_ms=15000,
                post_wait_ms=RENDER_POST_WAIT_MS,
                user_agent=BROWSER_UA,
            )
        except Exception as exc:
            logger.warning("snf_open_calls_render_unavailable", url=self.base_url, error=str(exc))
            return None
        if not content:
            return None
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=content,
            content_type=content_type,
        )

    def parse_html(self, html: str, page_url: str) -> list[OpportunityCandidate]:
        """Offline, testable parse of the rendered open-calls page."""
        tree = HTMLParser(html)
        cards = tree.css("article.topic-teaser")
        if not cards:
            logger.warning("snf_open_calls_shell", url=page_url)
            return []
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, tuple[datetime | None, datetime | None]] = {}
        seen: set[str] = set()
        for card in cards:
            anchor = card.css_first("a[href]")
            if anchor is None:
                continue
            href = (anchor.attributes.get("href") or "").strip()
            if not href:
                continue
            official_url = urljoin(page_url, href)
            if not is_detail_url(official_url) or official_url in seen:
                continue
            title_node = card.css_first("p.topic-teaser__title")
            title = clean_text(title_node.text() if title_node is not None else anchor.text())
            if len(title) < 4:
                continue
            seen.add(official_url)
            footer_node = card.css_first("p.topic-teaser__footer")
            footer = clean_text(footer_node.text()) if footer_node is not None else ""
            close_date = extract_close_date(footer) if footer else None
            authoritative[official_url] = (None, close_date)
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=ENTITY,
                    country=COUNTRY,
                    official_url=official_url,
                    summary=(footer or title)[:700],
                    categories=list(CATEGORIES),
                    topics=[SOURCE_KEY],
                    raw_text=(footer or title)[:2500],
                    confidence_score=0.7,
                    close_date=close_date,
                    external_id=slug_of(official_url),
                )
            )
        filled = thin_fill_candidates(candidates)
        restored: list[OpportunityCandidate] = []
        for candidate in filled:
            # `thin_fill` never decides a date this connector did not read from
            # its own date cell: a cell without a date stays None (+ mark).
            open_date, close_date = authoritative.get(candidate.official_url, (None, None))
            candidate.open_date = open_date
            candidate.close_date = close_date
            restored.append(mark_close_unknown(candidate) if close_date is None else candidate)
        return restored

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_html(raw.content, raw.url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not an SNF funding scheme")
        return ValidationResult(ok=True)
