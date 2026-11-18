"""ICGEB — International Centre for Genetic Engineering and Biotechnology.

Fuente: dos archivos WordPress del propio ICGEB —
``https://www.icgeb.org/grants/`` (CRP research grants) y
``https://www.icgeb.org/fellowship/`` (fellowships). Cada archivo sirve del lado
del servidor una lista ``ul.wp-block-post-template`` con un
``li.wp-block-post`` por convocatoria y el enlace a la ficha
(``/grants/<slug>/`` o ``/fellowships/<slug>/``). La ficha trae el título en
``h1.single-title`` y el plazo en un párrafo etiquetado del
``div.entry-content``.

Transporte (verificado en vivo, 2026-11-17): ``/grants/`` 200, 109,4 KB, 4
fichas; ``/fellowship/`` 200, 117,3 KB, 13 fichas; fichas 200, 113–125 KB. Dos
peticiones de archivo y como máximo una ficha por convocatoria (tope 12), igual
que el patrón de VR Suecia. El sitemap ``wp-sitemap-posts-{grants,fellowships}``
existe pero lista URLs sin fecha, así que el archivo es la vía.

``robots.txt`` legible (200, 114 bytes): sólo ``/wp-admin/`` (con la excepción
de ``admin-ajax.php``) y el sitemap. Los archivos y las fichas no están
cubiertos.

Fechas: el párrafo etiquetado ``Closing Dates for Applications:`` (grants) o
``Application Deadlines:`` (fellowships) es la única fuente de ``close_date``.
Cuando publica **dos** plazos (expresión de interés y solicitud completa) el
cierre es el **último**, que es el de la solicitud completa; ambos se documentan
en el resumen. La fecha de publicación de WordPress (``article:published_time``)
nunca se usa. Sin párrafo etiquetado: ``close_date=None`` + marca
``close-date-unknown``. La clase ``records-closed`` / ``groups-closed`` del
archivo es una taxonomía del tema y **no** se interpreta como estado.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from urllib.parse import urljoin, urlparse

import structlog
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import clean_text, extract_close_date, fetch_httpx_text
from app.connectors.common import thin_fill_candidates
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "icgeb"
BASE_URL = "https://www.icgeb.org/grants/"
ARCHIVE_URLS = (
    "https://www.icgeb.org/grants/",
    "https://www.icgeb.org/fellowship/",
)
ENTITY = "International Centre for Genetic Engineering and Biotechnology (ICGEB)"
COUNTRY = "International"
ALLOWED_DOMAINS = ("icgeb.org", "www.icgeb.org")
CATEGORIES = ["grants", "research", "biotechnology", "international"]

CALL_PATH_RE = re.compile(r"^/(grants|fellowships)/[^/]+/?$")

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown -- la ficha de ICGEB no publica "
    "línea de cierre; verificar en la ficha oficial]"
)

# "Closing Dates for Applications:" / "Closing Date for Applications:" para
# grants; "Application Deadlines:" para fellowships.
DEADLINE_LABEL_RE = re.compile(r"^(?:closing\s+dates?|application\s+deadlines?)\b", re.IGNORECASE)
_DAY_MONTH_YEAR_RE = re.compile(r"(?<!\d)(\d{1,2})\s+([A-Za-z]{3,9})\s+(\d{4})(?!\d)")
_MONTHS = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}

MAX_DETAIL_PAGES = 12
MAX_CANDIDATES = 40


def is_call_url(url: str) -> bool:
    """True when *url* is an ICGEB grant or fellowship sheet."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return bool(CALL_PATH_RE.match(parsed.path))


def slug_of(url: str) -> str:
    return urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]


def deadline_line(html: str) -> tuple[str, list[date]]:
    """Return the labelled deadline paragraph and every day it publishes.

    Only a paragraph that *starts* with the label decides the close: a date in
    the body of the sheet ("1 February 2027" starting date) is not a deadline.
    """
    tree = HTMLParser(html)
    for paragraph in tree.css("p"):
        text = clean_text(paragraph.text())
        if not DEADLINE_LABEL_RE.match(text):
            continue
        days: list[date] = []
        for match in _DAY_MONTH_YEAR_RE.finditer(text):
            month = _MONTHS.get(match.group(2)[:3].lower())
            if month is None:
                continue
            try:
                days.append(date(int(match.group(3)), month, int(match.group(1))))
            except ValueError:
                continue
        if days:
            return text, days
    return "", []


def closing_date(html: str) -> tuple[datetime | None, str]:
    """Closing date of a sheet: the **last** labelled deadline, or ``None``."""
    text, days = deadline_line(html)
    if not days:
        return None, text
    return extract_close_date(max(days).isoformat()), text


def sheet_title(html: str) -> str:
    tree = HTMLParser(html)
    heading = tree.css_first("h1.single-title") or tree.css_first("h1")
    return clean_text(heading.text()) if heading is not None else ""


def archive_links(html: str, page_url: str) -> list[str]:
    """Call sheets of an ICGEB archive page, in document order."""
    tree = HTMLParser(html)
    links: list[str] = []
    seen: set[str] = set()
    for item in tree.css("li.wp-block-post"):
        anchor = item.css_first("h2.wp-block-post-title a[href]")
        if anchor is None:
            anchor = item.css_first("a[href]")
        if anchor is None:
            continue
        url = urljoin(page_url, (anchor.attributes.get("href") or "").strip())
        if is_call_url(url) and url not in seen:
            seen.add(url)
            links.append(url)
    return links


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit unknown-close mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


@register(SOURCE_KEY)
class IcgebConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        # Two archive pages, then one sheet per call (bounded): the archive
        # lists the calls but no dates, and the sheet carries the labelled
        # deadline.
        archives: list[str] = []
        links: list[str] = []
        seen: set[str] = set()
        for url in ARCHIVE_URLS:
            try:
                final_url, html, _ = await fetch_httpx_text(
                    url,
                    fallback_content_type="text/html",
                    timeout_seconds=45,
                    retries=1,
                    playwright_fallback=False,
                )
            except Exception as exc:  # one dead archive never sinks the run
                logger.warning("icgeb_archive_failed", url=url, error=str(exc))
                continue
            archives.append(html)
            for link in archive_links(html, final_url):
                if link not in seen:
                    seen.add(link)
                    links.append(link)
        details: dict[str, str] = {}
        for link in links[:MAX_DETAIL_PAGES]:
            try:
                _, detail_html, _ = await fetch_httpx_text(
                    link,
                    fallback_content_type="text/html",
                    timeout_seconds=45,
                    retries=1,
                    playwright_fallback=False,
                )
            except Exception as exc:  # one dead sheet never sinks the run
                logger.warning("icgeb_detail_failed", url=link, error=str(exc))
                continue
            details[link] = detail_html
        return RawSourceResult(
            source_key=self.source_key,
            url=self.base_url,
            content=archives[0] if archives else "",
            content_type="text/html",
            metadata={"archives": archives, "details": details},
        )

    def parse_archives(
        self,
        pages: list[str],
        page_url: str,
        details: dict[str, str] | None = None,
    ) -> list[OpportunityCandidate]:
        """Offline, testable parse of the two archives plus their sheets."""
        sheets = details or {}
        anchors: dict[str, str] = {}
        order: list[str] = []
        for html, url in zip(pages, ARCHIVE_URLS):
            for link in archive_links(html, url):
                if link in anchors:
                    continue
                order.append(link)
                anchors[link] = ""
        tree_by_page = [HTMLParser(page) for page in pages]
        for tree in tree_by_page:
            for item in tree.css("li.wp-block-post"):
                anchor = item.css_first("h2.wp-block-post-title a[href]") or item.css_first(
                    "a[href]"
                )
                if anchor is None:
                    continue
                url = urljoin(page_url, (anchor.attributes.get("href") or "").strip())
                if url in anchors and not anchors[url]:
                    anchors[url] = clean_text(anchor.text())

        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, tuple[datetime | None, str]] = {}
        for url in order[:MAX_CANDIDATES]:
            archive_title = anchors.get(url, "")
            detail_html = sheets.get(url)
            close_date: datetime | None = None
            summary = archive_title
            if detail_html is not None:
                close_date, label_text = closing_date(detail_html)
                sheet = sheet_title(detail_html)
                if len(sheet) > 4:
                    archive_title = sheet
                if label_text:
                    summary = f"{archive_title}. {label_text}."
                else:
                    summary = f"{archive_title}. Closing line not published on the sheet."
            title = archive_title or slug_of(url).replace("-", " ")
            authoritative[url] = (close_date, summary)
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=ENTITY,
                    country=COUNTRY,
                    official_url=url,
                    summary=summary[:700],
                    categories=list(CATEGORIES),
                    topics=[SOURCE_KEY],
                    raw_text=summary[:2500],
                    confidence_score=0.78,
                    close_date=close_date,
                    external_id=slug_of(url),
                )
            )
        filled = thin_fill_candidates(candidates)
        restored: list[OpportunityCandidate] = []
        for candidate in filled:
            # `thin_fill` may read a start date or a publication date out of the
            # sheet text. Only the labelled deadline paragraph decides.
            close_date, summary = authoritative.get(
                candidate.official_url, (None, candidate.summary)
            )
            candidate.close_date = close_date
            candidate.summary = summary[:700] if summary else candidate.summary
            restored.append(mark_close_unknown(candidate) if close_date is None else candidate)
        return restored

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        pages = raw.metadata.get("archives") if raw.metadata else None
        details = raw.metadata.get("details") if raw.metadata else None
        if isinstance(pages, list) and pages:
            return self.parse_archives(
                [page for page in pages if isinstance(page, str)],
                self.base_url,
                details if isinstance(details, dict) else None,
            )
        return self.parse_archives([raw.content], raw.url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_call_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not an ICGEB call sheet")
        return ValidationResult(ok=True)
