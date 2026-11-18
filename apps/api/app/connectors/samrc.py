"""SAMRC — South African Medical Research Council.

Fuente: fichas de convocatoria del sitio, con la estructura común
``article.node--type-funding`` y la tabla ``div.item-information``:
``Call Name``, ``Call Number``, ``Opening date`` y ``Closing date``
("Closing date: 12 December 2025 - 15:59pm Close of Business").

Transporte (verificado en vivo, 2026-11-17): ``/funding/self-initiated-research``
(200, 303,2 KB) y ``/funding/conference-applications`` (200, 135,6 KB) publican
la tabla completa. **No hay índice**: ``/funding/funding``,
``/funding/request-for-applications``, la búsqueda Drupal
(``/search/node?keys=…``) y ``/sitemap.xml`` (redirige a la portada) no
enumeran los nodos ``funding``, así que el conector consulta una lista corta y
curada de fichas y documenta esa limitación en lugar de rastrear el sitio
entero.

``robots.txt`` legible (200, 2,0 KB, plantilla Drupal): ``Disallow`` de
``/core/``, ``/profiles/``, ``/admin/``, ``/search/``, ``/user/…``,
``/media/oembed`` …; ``/funding/`` no está cubierto.

Fechas: ``Closing date`` alimenta ``close_date`` y ``Opening date``
``open_date``, cada una pasada por el extractor compartido con su etiqueta.
Una ficha sin ``Closing date`` con día (p. ej. la convocatoria rotativa de
conferencias, que explica la regla de seis meses) sale con ``close_date=None`` y
la marca ``close-date-unknown``: la apertura nunca se promueve a cierre.
"""

from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import urljoin, urlparse

import structlog
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import (
    clean_text,
    extract_close_date,
    extract_open_date,
    fetch_httpx_text,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "samrc-southafrica"
BASE_URL = "https://www.samrc.ac.za/funding/self-initiated-research"
ENTITY = "South African Medical Research Council (SAMRC)"
COUNTRY = "South Africa"
ALLOWED_DOMAINS = ("samrc.ac.za", "www.samrc.ac.za")
CATEGORIES = ["grants", "research", "south-africa"]

# Fichas de convocatoria con la tabla ``item-information``. El sitio no tiene un
# índice que las enumere (ver docstring), así que la lista es explícita.
CALL_SHEET_PATHS = (
    "/funding/self-initiated-research",
    "/funding/conference-applications",
)
CALL_SHEET_URLS = tuple("https://www.samrc.ac.za" + path for path in CALL_SHEET_PATHS)

# Ficha de convocatoria: /funding/<slug> o /innovation/<slug>. Los hubs
# (/funding/funding, /funding/request-for-applications) quedan fuera.
DETAIL_PATH_RE = re.compile(r"^/(?:funding|innovation)/[^/]+$")
HUB_SLUGS = frozenset({"funding", "request-for-applications"})

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown -- la ficha no publica día de "
    "cierre (convocatoria rotativa); verificar en la ficha oficial]"
)

MAX_CANDIDATES = 20


def is_detail_url(url: str) -> bool:
    """True when *url* is a SAMRC call sheet, not a funding hub page."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    if not DETAIL_PATH_RE.match(parsed.path):
        return False
    slug = parsed.path.rstrip("/").rsplit("/", 1)[-1].lower()
    if parsed.path.startswith("/funding/"):
        return slug not in HUB_SLUGS
    return True


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit unknown-close mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


def slug_of(url: str) -> str:
    return urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]


def sheet_fields(html: str) -> dict[str, str]:
    """Return the ``item-information`` label → value map of a call sheet."""
    tree = HTMLParser(html)
    fields: dict[str, str] = {}
    for item in tree.css("div.item-information"):
        spans = item.css("span")
        if len(spans) < 2:
            continue
        label = clean_text(spans[0].text()).rstrip(":").strip().lower()
        value = clean_text(spans[1].text())
        if label and value:
            fields[label] = value
    return fields


def field_date(value: str, *, label: str, close: bool) -> datetime | None:
    """Parse one labelled field through the shared extractors."""
    if not value:
        return None
    text = f"{label}: {value}"
    return extract_close_date(text) if close else extract_open_date(text)


@register(SOURCE_KEY)
class SamrcConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        pages: dict[str, str] = {}
        for url in CALL_SHEET_URLS:
            try:
                _, html, _ = await fetch_httpx_text(
                    url,
                    fallback_content_type="text/html",
                    timeout_seconds=25,
                    retries=1,
                    playwright_fallback=False,
                )
            except Exception as exc:  # one dead sheet never sinks the run
                logger.warning("samrc_sheet_failed", url=url, error=str(exc))
                continue
            pages[url] = html
        return RawSourceResult(
            source_key=self.source_key,
            url=self.base_url,
            content=pages.get(self.base_url, ""),
            content_type="text/html",
            metadata={"detail_pages": pages},
        )

    def parse_call_sheets(self, pages: dict[str, str]) -> list[OpportunityCandidate]:
        """Offline, testable parse of the funding sheets."""
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, tuple[datetime | None, datetime | None]] = {}
        seen: set[str] = set()
        for page_url, html in pages.items():
            if not is_detail_url(page_url) or page_url in seen:
                continue
            fields = sheet_fields(html)
            if not fields:
                # Hub page without the call table: nothing to extract.
                continue
            seen.add(page_url)
            call_name = fields.get("call name", "")
            tree = HTMLParser(html)
            heading = tree.css_first("h1.post-title span") or tree.css_first("h1.post-title")
            title = call_name or (clean_text(heading.text()) if heading is not None else "")
            if len(title) < 4:
                continue
            open_date = field_date(
                fields.get("opening date", ""), label="Opening date", close=False
            )
            close_date = field_date(fields.get("closing date", ""), label="Deadline", close=True)
            parts: list[str] = []
            if call_name:
                parts.append(f"Call name: {call_name}")
            number = fields.get("call number", "")
            if number:
                parts.append(f"Call number: {number}")
            if fields.get("opening date"):
                parts.append(f"Opening date: {fields['opening date']}")
            if fields.get("closing date"):
                parts.append(f"Closing date: {fields['closing date']}")
            body = tree.css_first("div.field--name-body")
            if body is not None:
                parts.append(clean_text(body.text())[:400])
            summary = " · ".join(part for part in parts if part)
            authoritative[page_url] = (open_date, close_date)
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=ENTITY,
                    country=COUNTRY,
                    official_url=urljoin(page_url, urlparse(page_url).path),
                    summary=summary[:700] or title,
                    categories=list(CATEGORIES),
                    topics=[SOURCE_KEY],
                    raw_text=summary[:2500] or title,
                    confidence_score=0.76,
                    open_date=open_date,
                    close_date=close_date,
                    external_id=number or slug_of(page_url),
                )
            )
            if len(candidates) >= MAX_CANDIDATES:
                break
        filled = thin_fill_candidates(candidates)
        restored: list[OpportunityCandidate] = []
        for candidate in filled:
            # `thin_fill` never decides a date this connector did not read from
            # its own "Opening date"/"Closing date" field: without one, None (+ mark).
            open_date, close_date = authoritative.get(candidate.official_url, (None, None))
            candidate.open_date = open_date
            candidate.close_date = close_date
            restored.append(mark_close_unknown(candidate) if close_date is None else candidate)
        return restored

    def parse_html(self, html: str, page_url: str) -> list[OpportunityCandidate]:
        return self.parse_call_sheets({page_url: html})

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        pages = raw.metadata.get("detail_pages") if raw.metadata else None
        if isinstance(pages, dict) and pages:
            return self.parse_call_sheets(
                {url: html for url, html in pages.items() if isinstance(html, str)}
            )
        return self.parse_html(raw.content, raw.url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not a SAMRC call sheet")
        return ValidationResult(ok=True)
