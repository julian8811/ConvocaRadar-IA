"""Gavi — funding opportunities for civil society organisations (international).

Fuente: ``https://www.gavi.org/our-work/funding-civil-society-organisations/application-guidance``.
Gavi publica sus llamados abiertos **en esa página**, bajo el bloque
``h3#grant`` ("Latest grant opportunities"): un ``div.boxout`` por llamado con
el título en el ``h4``, el enlace a la guía en ``/news/document-library/<slug>``
y una lista ``ul > li`` con el calendario:

    Applications open Tuesday 7 July 2026 at 16:00 (Maputo time)
    Applications close Tuesday 4 August, at 17:00 (Maputo time)

Transporte y acceso (verificado en vivo, 2026-11-18): HTTP plano, 200
``text/html``, 206,5 KB; el bloque trae **un** llamado publicado (Mozambique,
cierre 4 de agosto de 2026). ``robots.txt`` legible (200, ``text/plain``,
3.480 bytes): ``Crawl-delay: 20``, ``Disallow: /*?`` (cualquier query string),
``/search`` y los comunicados de prensa. La página del bloque no lleva query
string y no está prohibida, y el conector hace **una sola petición por
corrida**, así que el ``Crawl-delay`` se respeta por construcción. Sin login
ni WAF.

No se usa el resto del sitio: ``/opportunities``, ``/procurement`` y
``/tenders`` responden **404** (medido), así que este bloque es el único
listado de convocatorias que Gavi sirve en su propio dominio. Las licitaciones
de suministros se publican en UNGM, cubierto por ``ungm-notices``.

Fechas: sólo el ``li`` etiquetado decide. ``Applications open`` alimenta
``open_date`` y ``Applications close`` el ``close_date``; la línea del webinar
trae otra fecha y nunca se promueve a cierre. La línea de cierre no repite el
año ("4 August, at 17:00"): el año se toma de la línea de apertura del mismo
llamado (viene explícito, "7 July 2026"); si ninguna de las dos lo publica, el
candidato sale con ``close_date=None`` y la marca ``close-date-unknown``.
La fecha autoritativa se restaura **después** de ``thin_fill_candidates``.

``official_url`` es la guía del llamado en ``gavi.org``. Los enlaces de
inscripción al webinar (Zoom) y de la plataforma de postulación (Grantelope)
son de terceros: no son URL de la fuente ni entran en ``allowed_domains``.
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
    normalize_text,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "gavi"
BASE_URL = "https://www.gavi.org/our-work/funding-civil-society-organisations/application-guidance"
ENTITY = "Gavi, the Vaccine Alliance"
COUNTRY = "International"
ALLOWED_DOMAINS = ("gavi.org", "www.gavi.org")
CATEGORIES = ["grants", "health", "vaccines", "civil-society", "international"]

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown -- el llamado no publica la línea "
    "'Applications close'; verificar en la guía oficial]"
)

# Guía del llamado dentro del propio Gavi (document library de Drupal).
DETAIL_PATH_RE = re.compile(r"^/news/document-library/[a-z0-9-]+$", re.IGNORECASE)

MAX_CANDIDATES = 12

# "Tuesday 7 July 2026" / "Tuesday 4 August, at 17:00" (sin año).
_LABELLED_DATE_RE = re.compile(r"(\d{1,2})\s+([A-Za-z]{3,9})\.?,?\s*(\d{4})?", re.IGNORECASE)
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

# El h4 repite el formato del documento y los idiomas después del título.
_TITLE_SUFFIX_RE = re.compile(r"\s*\(PDF[^)]*\)|\s*:\s*English\s*\|\s*Portuguese\s*$")


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit unknown-close mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


def is_detail_url(url: str) -> bool:
    """True when *url* is a Gavi call-guidance document page."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return bool(DETAIL_PATH_RE.match(parsed.path))


def clean_call_title(value: str | None) -> str:
    """Drop the ``(PDF, 620 KB)`` / ``: English | Portuguese`` h4 decoration."""
    text = clean_text(value)
    for _ in range(3):
        stripped = _TITLE_SUFFIX_RE.sub("", text).strip()
        if stripped == text:
            break
        text = stripped
    return text.strip(" -–:")


def parse_labelled_date(value: str | None, *, fallback_year: int | None = None) -> datetime | None:
    """Parse ``7 July 2026`` / ``4 August`` into a datetime.

    The year is optional because the closing line omits it; when absent the
    caller's ``fallback_year`` (taken from the opening line of the same call)
    is used. Without either, nothing is invented and ``None`` is returned.
    """
    match = _LABELLED_DATE_RE.search(clean_text(value))
    if match is None:
        return None
    month = _MONTHS.get(match.group(2)[:3].lower())
    if month is None:
        return None
    year = int(match.group(3)) if match.group(3) else fallback_year
    if year is None:
        return None
    try:
        return datetime(year, month, int(match.group(1)))
    except ValueError:
        return None


def _boxout_lines(boxout) -> list[str]:
    return [clean_text(item.text()) for item in boxout.css("ul li")]


def _labelled_lines(lines: list[str]) -> tuple[str | None, str | None]:
    """Return (open line, close line) from the boxout schedule lines."""
    open_line: str | None = None
    close_line: str | None = None
    for line in lines:
        lowered = normalize_text(line)
        if open_line is None and lowered.startswith("applications open"):
            open_line = line
        elif close_line is None and lowered.startswith("applications close"):
            close_line = line
    return open_line, close_line


def _detail_link(boxout, page_url: str) -> tuple[str, str]:
    """Return (official_url, link title) of the call guidance document."""
    fallback = ("", "")
    for anchor in boxout.css("h4 a[href]"):
        href = (anchor.attributes.get("href") or "").strip()
        if not href:
            continue
        absolute = urljoin(page_url, href)
        if not is_detail_url(absolute):
            continue
        title = clean_text(anchor.attributes.get("title"))
        if fallback[0] == "":
            fallback = (absolute, title)
        if normalize_text(anchor.text()) in {"english", "en"}:
            return absolute, title
    return fallback


@register(SOURCE_KEY)
class GaviCsoFundingConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        from app.connectors.common import fetch_httpx_text

        try:
            final_url, html, content_type = await fetch_httpx_text(
                self.base_url,
                fallback_content_type="text/html",
                timeout_seconds=45,
                retries=1,
                playwright_fallback=False,
            )
        except Exception as exc:
            logger.warning("gavi_fetch_failed", url=self.base_url, error=str(exc))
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
        """Offline, testable parse of the "Latest grant opportunities" block."""
        tree = HTMLParser(html)
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, tuple[datetime | None, datetime | None]] = {}
        seen: set[str] = set()
        for boxout in tree.css("div.boxout"):
            open_line, close_line = _labelled_lines(_boxout_lines(boxout))
            if open_line is None and close_line is None:
                # Bloque informativo (webinar, guías): no es un llamado.
                continue
            official_url, link_title = _detail_link(boxout, page_url)
            if not official_url or official_url in seen:
                continue
            heading = boxout.css_first("h4")
            title = link_title or clean_call_title(heading.text() if heading is not None else "")
            if len(title) < 8:
                continue
            seen.add(official_url)
            open_date = parse_labelled_date(open_line)
            close_date = parse_labelled_date(
                close_line,
                fallback_year=open_date.year if open_date is not None else None,
            )
            authoritative[official_url] = (open_date, close_date)
            schedule = " · ".join(clean_text(line) for line in (open_line, close_line) if line)
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=ENTITY,
                    country=COUNTRY,
                    official_url=official_url,
                    language="en",
                    summary=schedule[:700] or title,
                    categories=list(CATEGORIES),
                    topics=[SOURCE_KEY],
                    raw_text=f"{title}. {schedule}. {clean_text(boxout.text())}"[:2500],
                    confidence_score=0.8,
                    open_date=open_date,
                    close_date=close_date,
                    external_id=urlparse(official_url).path.rsplit("/", 1)[-1],
                )
            )
            if len(candidates) >= MAX_CANDIDATES:
                break
        filled = thin_fill_candidates(candidates)
        restored: list[OpportunityCandidate] = []
        for candidate in filled:
            # `thin_fill` reads every date in the boxout text (the webinar line
            # included). Only the labelled open/close lines decide.
            open_date, close_date = authoritative.get(candidate.official_url, (None, None))
            candidate.open_date = open_date
            candidate.close_date = close_date
            restored.append(mark_close_unknown(candidate) if close_date is None else candidate)
        if not restored:
            logger.warning("gavi_no_candidates", url=page_url)
        return restored

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_html(raw.content, raw.url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not a Gavi call guidance page")
        return ValidationResult(ok=True)
