"""ICMR — Indian Council of Medical Research (India).

Fuente: ``https://www.icmr.gov.in/call-for-proposals`` — tabla HTML servida por
el propio sitio (``table.table`` con una fila por convocatoria). Columnas:
``Serial Number``, ``Title``, ``Last Date`` (``Dec. 7, 2026``), ``Link To Apply``
y ``Document``. La fila publica el día de cierre, así que **no** hace falta
pedir ninguna ficha: una petición por corrida.

Transporte (verificado en vivo, 2026-11-17): 200, ``text/html``, 115,1 KB, 15
filas, todas con celda ``Last Date`` y con el PDF de la convocatoria en la
columna ``Document``. El archivo del tablero está en
``/call-for-proposals?archive=1`` y los resultados en
``/call-for-proposal-results``; el conector sólo lee el tablero vigente.

``robots.txt`` legible (200, 68 bytes): ``User-agent: *`` / ``Allow: /`` y el
sitemap. No hay ``Crawl-delay``.

``official_url`` es el PDF de la convocatoria en ``icmr.gov.in`` (el único
documento autoritativo enlazado por la fila). La columna ``Link To Apply``
apunta a ``https://epms.icmr.org.in``, que es el portal de postulación de
terceros: nunca se usa como URL de la fuente ni entra en ``allowed_domains``.

Fechas: ``Last Date`` es el único campo que alimenta ``close_date``. Si la celda
viene vacía el candidato sale con ``close_date=None`` y la marca
``close-date-unknown``: el texto del título ("(Last date of submission: …)") se
documenta pero jamás se promueve a cierre.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from urllib.parse import urlparse

import structlog
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import (
    clean_text,
    extract_close_date,
    fetch_httpx_text,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "icmr-india"
BASE_URL = "https://www.icmr.gov.in/call-for-proposals"
ENTITY = "Indian Council of Medical Research (ICMR)"
COUNTRY = "India"
ALLOWED_DOMAINS = ("icmr.gov.in", "www.icmr.gov.in")
CATEGORIES = ["grants", "research", "health", "india"]

# Documento de la convocatoria dentro del propio ICMR.
DOCUMENT_PATH_PREFIX = "/icmrobject/uploads/Call/"
DOCUMENT_PATH_RE = re.compile(r"^/icmrobject/uploads/Call/[^/]+\.pdf$", re.IGNORECASE)

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown -- la fila del tablero no publica "
    "día de cierre; verificar en el documento oficial]"
)

# "Dec. 7, 2026" / "Jan. 20, 2027": el mes puede venir abreviado con punto.
_CALL_DATE_RE = re.compile(r"([A-Za-z]{3,9})\.?\s+(\d{1,2}),\s*(\d{4})")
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
# El título de la fila repite el plazo entre paréntesis; se recorta del título
# para no duplicar la fecha en el nombre de la convocatoria.
_TITLE_DEADLINE_RE = re.compile(
    r"\s*\((?:last\s+date(?:\s+of\s+submission)?|deadline)\s*:[^)]*\)\s*$", re.IGNORECASE
)

MAX_CANDIDATES = 80


def parse_call_date(value: str | None) -> date | None:
    """Parse the ``Last Date`` cell (``Dec. 7, 2026``) into a calendar day."""
    match = _CALL_DATE_RE.search(clean_text(value or ""))
    if match is None:
        return None
    month = _MONTHS.get(match.group(1)[:3].lower())
    if month is None:
        return None
    try:
        return date(int(match.group(3)), month, int(match.group(2)))
    except ValueError:
        return None


def is_document_url(url: str) -> bool:
    """True when *url* is an ICMR call document under /icmrobject/uploads/Call/."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return bool(DOCUMENT_PATH_RE.match(parsed.path))


def document_url(row) -> str | None:
    """Return the ICMR-hosted call document of a row, ignoring apply portals."""
    for anchor in row.css("a[href]"):
        href = (anchor.attributes.get("href") or "").strip()
        if href and is_document_url(href):
            return href
    return None


def trimmed_title(value: str) -> str:
    return clean_text(_TITLE_DEADLINE_RE.sub("", clean_text(value)))


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit unknown-close mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


@register(SOURCE_KEY)
class IcmrIndiaConnector:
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
                fallback_content_type="text/html",
                timeout_seconds=45,
                retries=1,
                playwright_fallback=False,
            )
        except Exception as exc:
            logger.warning("icmr_fetch_failed", url=self.base_url, error=str(exc))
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
        """Offline, testable parse of the ICMR call-for-proposals table."""
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, datetime | None] = {}
        seen: set[str] = set()
        tree = HTMLParser(html)
        for row in tree.css("table.table tbody tr"):
            cells = row.css("td")
            if len(cells) < 5:
                continue
            title = trimmed_title(cells[1].text())
            if len(title) < 8:
                continue
            official_url = document_url(cells[4])
            if official_url is None or official_url in seen:
                continue
            seen.add(official_url)
            close_day = parse_call_date(cells[2].text())
            close_date = (
                extract_close_date(close_day.isoformat()) if close_day is not None else None
            )
            date_label = clean_text(cells[2].text())
            summary = (
                f"{title}. Last date: {date_label}."
                if date_label and close_date is not None
                else f"{title}. Last date not published on the board."
            )
            authoritative[official_url] = close_date
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=ENTITY,
                    country=COUNTRY,
                    official_url=official_url,
                    summary=summary[:700],
                    categories=list(CATEGORIES),
                    topics=[SOURCE_KEY],
                    raw_text=clean_text(row.text())[:2500],
                    confidence_score=0.78,
                    close_date=close_date,
                    external_id=official_url.rsplit("/", 1)[-1].removesuffix(".pdf"),
                )
            )
            if len(candidates) >= MAX_CANDIDATES:
                break
        filled = thin_fill_candidates(candidates)
        restored: list[OpportunityCandidate] = []
        for candidate in filled:
            # `thin_fill` reads dates out of raw_text (the row repeats the
            # deadline in its title). Only the `Last Date` cell decides: any
            # other date stays documentation, never a close.
            close_date = authoritative.get(candidate.official_url)
            candidate.close_date = close_date
            restored.append(mark_close_unknown(candidate) if close_date is None else candidate)
        return restored

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_html(raw.content, raw.url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_document_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not an ICMR call document")
        return ValidationResult(ok=True)
