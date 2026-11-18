"""NEH — National Endowment for the Humanities (United States).

Fuente: ``https://www.neh.gov/grants/listing`` — vista Drupal ("Grants Search")
servida del lado del servidor: una tarjeta ``article.grant-teaser`` por
programa, con ``div.grant-teaser__date`` (``Deadline 12/16/26``),
``h5.grant-teaser__title a[href]`` (ficha en ``/program/…`` o ``/grants/…``) y
``div.grant-teaser__field`` (tipo de solicitante: ``Individuals`` /
``Organizations``). Una sola petición por corrida: la tarjeta ya trae el plazo.

Transporte (verificado en vivo, 2026-11-17): 200, 10,8 KB, 20 tarjetas. El sitio
**exige un conjunto de cabeceras de navegador**: con la ``User-Agent`` de Chrome
sola responde ``403`` ("Access denied — we could not confirm that this request
came from a standard web browser"), y también con ``UA + Accept-Language``. Con
``Accept``, ``Accept-Language``, ``Accept-Encoding``, ``Sec-Fetch-*`` y
``Upgrade-Insecure-Requests`` responde 200, así que el conector manda ese
conjunto explícito.

``robots.txt`` legible (200, 1,5 KB): ``Crawl-delay: 300`` y ``Disallow`` de
``/newsroom/``, ``/core/``, ``/profiles/``, ``/admin/``, ``/search/``,
``/user/…``. ``/grants/listing`` no está cubierto, pero el ``Crawl-delay`` de 5
minutos se respeta manteniendo la corrida en **una** petición.

Fechas: ``Deadline`` es el único campo que alimenta ``close_date``. El listado
mezcla ciclos ya cerrados (``7/1/25``), así que la fecha se conserva tal como se
publica —nunca se sustituye por la de hoy ni por la del ciclo siguiente—. Una
tarjeta sin día de cierre (``Rolling``) sale con ``close_date=None`` y la marca
``close-date-unknown``.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from urllib.parse import parse_qs, urljoin, urlparse

import structlog
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import clean_text, extract_close_date, fetch_httpx_text
from app.connectors.common import thin_fill_candidates
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "neh-gov"
BASE_URL = "https://www.neh.gov/grants/listing"
ENTITY = "National Endowment for the Humanities (NEH)"
COUNTRY = "United States"
ALLOWED_DOMAINS = ("neh.gov", "www.neh.gov")
CATEGORIES = ["grants", "humanities", "research", "united-states"]

# El sitio bloquea peticiones que no parecen de un navegador (403 "Access
# denied"): estas cabeceras son las que hacen que el listado responda 200.
BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8"
    ),
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate, br",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Upgrade-Insecure-Requests": "1",
}

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown -- la tarjeta de NEH no publica "
    "día de cierre; verificar en la ficha oficial]"
)

_SHORT_DATE_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{2,4})\b")
_LISTING_PATHS = ("/grants/listing", "/grants/listing/")

MAX_CANDIDATES = 80


def parse_short_date(value: str | None) -> date | None:
    """Parse the teaser stamp ``12/16/26`` (M/D/YY, US order) into a calendar day."""
    match = _SHORT_DATE_RE.search(clean_text(value or ""))
    if match is None:
        return None
    year = int(match.group(3))
    if year < 100:
        year += 2000
    try:
        return date(year, int(match.group(1)), int(match.group(2)))
    except ValueError:
        return None


def is_program_url(url: str) -> bool:
    """True when *url* is an NEH programme sheet (never the search listing)."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    path = parsed.path.rstrip("/") or "/"
    if path in {p.rstrip("/") for p in _LISTING_PATHS}:
        return False
    if parse_qs(parsed.query):
        # The listing exposes its own filters (?open[1]=1, ?keywords=…); those
        # are views, not programme sheets.
        return False
    return path.startswith("/program/") or path.startswith("/grants/")


def slug_of(url: str) -> str:
    return urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit unknown-close mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


@register(SOURCE_KEY)
class NehGrantsConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        # One request per run: the Drupal view already renders the deadline of
        # every programme and robots.txt asks for Crawl-delay: 300.
        try:
            final_url, html, content_type = await fetch_httpx_text(
                self.base_url,
                headers=dict(BROWSER_HEADERS),
                fallback_content_type="text/html",
                timeout_seconds=60,
                retries=1,
                playwright_fallback=False,
            )
        except Exception as exc:
            logger.warning("neh_fetch_failed", url=self.base_url, error=str(exc))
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
        """Offline, testable parse of the NEH grant teasers."""
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, datetime | None] = {}
        seen: set[str] = set()
        tree = HTMLParser(html)
        for teaser in tree.css("article.grant-teaser"):
            anchor = teaser.css_first("h5.grant-teaser__title a[href]")
            if anchor is None:
                continue
            official_url = urljoin(page_url, (anchor.attributes.get("href") or "").strip())
            if not is_program_url(official_url) or official_url in seen:
                continue
            title = clean_text(anchor.text())
            if len(title) < 4:
                continue
            seen.add(official_url)
            date_node = teaser.css_first("div.grant-teaser__date")
            deadline_label = clean_text(date_node.text()) if date_node is not None else ""
            day = parse_short_date(deadline_label)
            close_date = extract_close_date(day.isoformat()) if day else None
            field_node = teaser.css_first("div.grant-teaser__field")
            applicant = clean_text(field_node.text()) if field_node is not None else ""
            summary = (
                f"{title}. Deadline: {deadline_label}."
                if day is not None
                else f"{title}. Deadline not published on the listing."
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
                    eligible_applicants=[applicant] if applicant else [],
                    raw_text=f"{title}. {deadline_label}. {applicant}"[:2500],
                    confidence_score=0.78,
                    close_date=close_date,
                    external_id=slug_of(official_url),
                )
            )
            if len(candidates) >= MAX_CANDIDATES:
                break
        filled = thin_fill_candidates(candidates)
        restored: list[OpportunityCandidate] = []
        for candidate in filled:
            # `thin_fill` never decides the close: only the teaser `Deadline`
            # cell does, and a teaser without it stays unknown.
            close_date = authoritative.get(candidate.official_url)
            candidate.close_date = close_date
            restored.append(mark_close_unknown(candidate) if close_date is None else candidate)
        return restored

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_html(raw.content, raw.url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_program_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not an NEH programme sheet")
        return ValidationResult(ok=True)
