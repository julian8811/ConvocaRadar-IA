"""Nuffield Foundation — convocatorias abiertas ("Funding for research").

Fuente: ``https://www.nuffieldfoundation.org/funding-for-research``. El listado
"Current funding opportunities" es ``ul.fund-cards``; cada convocatoria es un
``li.fund-card`` con

- estado: ``span.fund-card-tag--open`` / ``span.fund-card-tag--closed``
- título: ``h3.fund-card-title``
- ficha: ``a[href]`` (``/funding-for-research/<slug>``)
- metadatos: ``ul.fund-card-meta > li``, uno de ellos con
  ``Outline application deadline: <texto>``

Medición en vivo (2026-11-18): HTTP plano, 200 ``text/html``, 30.487 bytes, **7
tarjetas y 3 abiertas**. Los tres plazos tal como los publica el listado:

- Main Grants: ``Outline application deadline: April 2027`` — sin día.
- Extending Healthier Working Lives: ``... 14 January`` — sin año.
- Essential Employment Skills Fund: ``... 11.59pm 10 December 2026`` — completa.

De ahí la regla de fechas: la etiqueta exige día, mes y año, así que las dos
primeras no producen ``close_date``. La ficha de Extending sí publica el año en
su cronograma ("How to apply / Timetable": ``Deadline for outline applications:
14 January 2027``), así que el conector pide **hasta ``MAX_DETAIL_PAGES`` fichas**
y sólo las de tarjetas abiertas cuya etiqueta no trae fecha completa. Main Grants
sólo repite ``April 2027``: queda ``close_date=None`` + marca
``close-date-unknown``. Resultado: 3 candidatos, **2 con fecha**.

``robots.txt`` legible (200, ``text/plain``, 220 bytes): ``User-agent: *`` con
``Disallow: /wp-admin/`` y ``Allow: /wp-admin/admin-ajax.php``, más la excepción
de Twitterbot. Sin ``Crawl-delay``. El listado y las fichas no están prohibidos.

``open_date`` queda en ``None``: ni el listado ni las fichas publican apertura.
La fecha autoritativa se restaura **después** de ``thin_fill_candidates``, que si
no tomaría la fecha del cronograma equivocado (``Deadline for full applications:
April 2027``, «Requests for full applications: March 2027») o inventaría el día
de un plazo que sólo trae mes.
"""

from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import urlparse

import structlog
from selectolax.lexbor import LexborHTMLParser as HTMLParser
from selectolax.lexbor import LexborNode

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import (
    BROWSER_UA,
    clean_text,
    extract_close_date_from_labels,
    fetch_httpx_text,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "nuffield-foundation"
BASE_URL = "https://www.nuffieldfoundation.org/funding-for-research"
ENTITY = "Nuffield Foundation"
COUNTRY = "United Kingdom"
ALLOWED_DOMAINS = ("nuffieldfoundation.org", "www.nuffieldfoundation.org")
CATEGORIES = ["grants", "research", "social sciences", "united kingdom"]

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown -- el listado de Nuffield Foundation "
    "publica un plazo sin día o sin año; verificar la fecha de cierre en la ficha "
    "oficial]"
)

#: Etiqueta de la tarjeta del listado.
CARD_LABELS = ("Outline application deadline",)
#: Etiqueta del cronograma de la ficha ("How to apply / Timetable").
DETAIL_LABELS = ("Deadline for outline applications",)

MAX_CANDIDATES = 20
#: Fichas que se piden por corrida (sólo tarjetas abiertas sin fecha completa).
MAX_DETAIL_PAGES = 3

REQUEST_HEADERS = {
    "User-Agent": BROWSER_UA,
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "en-GB,en;q=0.9",
}

DETAIL_PATH_RE = re.compile(r"^/funding-for-research/([a-z0-9-]+)/?$", re.IGNORECASE)


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit unknown-close mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


def parse_outline_deadline(text: str | None) -> datetime | None:
    """Fecha de la etiqueta del listado ``Outline application deadline:``.

    Exige día, mes y año: ``April 2027`` y ``14 January`` devuelven ``None``.
    """
    if not text:
        return None
    return extract_close_date_from_labels(text, labels=CARD_LABELS)


def parse_timetable_deadline(text: str | None) -> datetime | None:
    """Fecha del cronograma de la ficha (``Deadline for outline applications:``)."""
    if not text:
        return None
    return extract_close_date_from_labels(text, labels=DETAIL_LABELS)


def is_open_funding_url(url: str) -> bool:
    """True cuando *url* es una ficha ``/funding-for-research/<slug>`` del host."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return bool(DETAIL_PATH_RE.match(parsed.path))


def slug_of(url: str) -> str:
    match = DETAIL_PATH_RE.match(urlparse(url).path)
    return match.group(1).lower() if match else ""


def _has_open_tag(card: LexborNode) -> bool:
    tag = card.css_first("span.fund-card-tag")
    if tag is None:
        return False
    classes = tag.attributes.get("class") or ""
    return "fund-card-tag--open" in classes


def _card_title(card: LexborNode) -> str:
    node = card.css_first("h3.fund-card-title") or card.css_first("h3")
    return clean_text(node.text()) if node is not None else ""


def _card_link(card: LexborNode) -> str:
    anchor = card.css_first("a[href]")
    if anchor is None:
        return ""
    return (anchor.attributes.get("href") or "").strip()


def _card_meta(card: LexborNode) -> list[str]:
    return [clean_text(item.text()) for item in card.css("ul.fund-card-meta > li")]


def _card_deadline_text(meta: list[str]) -> str:
    for item in meta:
        if item.lower().startswith(CARD_LABELS[0].lower()):
            return item
    return ""


def _needs_detail(deadline_text: str, close_date: datetime | None) -> bool:
    """Sólo se pide la ficha si la tarjeta declara plazo pero sin fecha completa."""
    return bool(deadline_text) and close_date is None


def page_text(html: str) -> str:
    tree = HTMLParser(html)
    body = tree.body
    return clean_text(body.text()) if body is not None else clean_text(html)


@register(SOURCE_KEY)
class NuffieldFoundationConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        try:
            final_url, html, content_type = await fetch_httpx_text(
                self.base_url,
                headers=REQUEST_HEADERS,
                fallback_content_type="text/html",
                timeout_seconds=45,
                retries=1,
                playwright_fallback=False,
            )
        except Exception as exc:
            logger.warning("nuffield_fetch_failed", url=self.base_url, error=str(exc))
            return RawSourceResult(
                source_key=self.source_key,
                url=self.base_url,
                content="",
                content_type="text/html",
                metadata={"fetch_error": str(exc)},
            )
        detail_pages: dict[str, str] = {}
        for url in self.detail_urls_needed(html, final_url):
            try:
                page_url, detail_html, _ = await fetch_httpx_text(
                    url,
                    headers=REQUEST_HEADERS,
                    fallback_content_type="text/html",
                    timeout_seconds=30,
                    retries=1,
                    playwright_fallback=False,
                )
            except Exception as exc:  # una ficha caída no hunde la corrida
                logger.warning("nuffield_detail_failed", url=url, error=str(exc))
                continue
            detail_pages[url] = detail_html
            _ = page_url
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=html,
            content_type=content_type,
            metadata={"detail_pages": detail_pages},
        )

    def detail_urls_needed(self, html: str, page_url: str) -> list[str]:
        """Fichas a pedir: tarjetas abiertas con plazo declarado sin fecha completa."""
        tree = HTMLParser(html)
        needed: list[str] = []
        for card in tree.css("li.fund-card"):
            if not _has_open_tag(card):
                continue
            official_url = _card_link(card)
            if not official_url or not is_open_funding_url(official_url):
                continue
            deadline_text = _card_deadline_text(_card_meta(card))
            if not _needs_detail(deadline_text, parse_outline_deadline(deadline_text)):
                continue
            if official_url not in needed:
                needed.append(official_url)
            if len(needed) >= MAX_DETAIL_PAGES:
                break
        _ = page_url
        return needed

    def parse_html(
        self,
        html: str,
        page_url: str,
        detail_pages: dict[str, str] | None = None,
    ) -> list[OpportunityCandidate]:
        """Offline, testable parse of the funding cards (plus optional detail pages)."""
        tree = HTMLParser(html)
        pages = detail_pages or {}
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, datetime | None] = {}
        seen: set[str] = set()
        for card in tree.css("li.fund-card"):
            if not _has_open_tag(card):
                continue
            official_url = _card_link(card)
            if not official_url or official_url in seen or not is_open_funding_url(official_url):
                continue
            title = _card_title(card)
            if len(title) < 5:
                continue
            seen.add(official_url)
            meta = _card_meta(card)
            deadline_text = _card_deadline_text(meta)
            close_date = parse_outline_deadline(deadline_text)
            if close_date is None and official_url in pages:
                # El listado no publica el año; el cronograma de la ficha sí.
                close_date = parse_timetable_deadline(page_text(pages[official_url]))
            authoritative[official_url] = close_date
            detail_text = clean_text(card.text())
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=ENTITY,
                    country=COUNTRY,
                    official_url=official_url,
                    language="en",
                    summary=f"{title}. {deadline_text}".strip(" .")[:700] or title,
                    categories=list(CATEGORIES),
                    topics=[SOURCE_KEY],
                    raw_text=f"{title}. {detail_text}"[:2500],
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
            close_date = authoritative.get(candidate.official_url)
            # `thin_fill` fabricaría el 1 de abril desde "April 2027" o tomaría
            # la fecha de otro hito del cronograma; sólo la etiqueta de plazo
            # decide el cierre, y la ficha no publica apertura.
            candidate.open_date = None
            candidate.close_date = close_date
            restored.append(mark_close_unknown(candidate) if close_date is None else candidate)
        if not restored:
            logger.warning("nuffield_no_candidates", url=page_url)
        return restored

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        if not raw.content:
            return []
        pages = raw.metadata.get("detail_pages") if raw.metadata else None
        return self.parse_html(
            raw.content,
            raw.url or self.base_url,
            detail_pages=pages if isinstance(pages, dict) else None,
        )

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_open_funding_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not a Nuffield funding sheet")
        return ValidationResult(ok=True)
