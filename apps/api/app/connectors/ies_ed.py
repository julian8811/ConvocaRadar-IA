"""IES — Institute of Education Sciences, U.S. Department of Education.

Fuente: ``https://ies.ed.gov/funding`` — página Drupal que sirve, del lado del
servidor, una tarjeta por *Request for Applications* vigente
(``div.ies-dynamic-content__item--rfa``) con el título
(``h3.ies-dynamic-content__heading``), un resumen y el enlace a la ficha
(``a.ies-callout-link``, ``/funding/grants/<año>/<slug>``). Las tarjetas **no**
publican fechas: eso vive en la ficha, cuyo *hero* trae el estado
(``span.ies-hero__status``: ``Open`` / ``Closed``), el
``Letter of intent due`` (``ies-hero__value-pair--intent-date``) y el
``Application deadline`` (``ies-hero__value-pair--deadline-date``).

Transporte (verificado en vivo, 2026-11-17): listado 200, 67,5 KB, 5 tarjetas
FY 2027; fichas 200, 36–40 KB. El buscador ``/funding/grants`` es un listado
dinámico (``data-pagetype="dynamic-listing"``) que se rellena desde
``api.ies.ed.gov``; no se usa. ``/sitemap.xml`` es un índice que apunta a
``nces.ed.gov``, así que tampoco enumera las convocatorias. Por eso el
transporte es: una petición al listado y una ficha por tarjeta (máximo 8).

``robots.txt`` legible (200, 2,1 KB, plantilla Drupal): ``Disallow`` de
``/search/``, ``/core/``, ``/profiles/``, ``/admin/``, ``/user/…``; ``/funding/``
y ``/funding/grants/…`` no están cubiertos.

Fechas: sólo ``Application deadline`` alimenta ``close_date``. El
``Letter of intent due`` se documenta en el resumen y nunca se toma como cierre.
La ficha que se declara ``Closed`` no produce candidato. Sin ficha descargada no
hay fecha: ``close_date=None`` + marca ``close-date-unknown``.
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

SOURCE_KEY = "ies-ed"
BASE_URL = "https://ies.ed.gov/funding"
ENTITY = "Institute of Education Sciences (IES), U.S. Department of Education"
COUNTRY = "United States"
ALLOWED_DOMAINS = ("ies.ed.gov", "www.ies.ed.gov")
CATEGORIES = ["grants", "research", "education", "united-states"]

RFA_PATH_RE = re.compile(r"^/funding/grants/\d{4}/[^/]+/?$")

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown -- la ficha del IES no publica "
    "Application deadline; verificar en la ficha oficial]"
)

_DEADLINE_DAY_RE = re.compile(r"([A-Za-z]{3,9})\s+(\d{1,2}),\s*(\d{4})")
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

MAX_DETAIL_PAGES = 8
MAX_CANDIDATES = 40


def parse_deadline(value: str | None) -> date | None:
    """Parse an IES deadline stamp (``Dec 11, 2026 11:59:59 PM EST``) to a day."""
    match = _DEADLINE_DAY_RE.search(clean_text(value or ""))
    if match is None:
        return None
    month = _MONTHS.get(match.group(1)[:3].lower())
    if month is None:
        return None
    try:
        return date(int(match.group(3)), month, int(match.group(2)))
    except ValueError:
        return None


def is_rfa_url(url: str) -> bool:
    """True when *url* is an IES RFA sheet under /funding/grants/<year>/<slug>."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return bool(RFA_PATH_RE.match(parsed.path))


def slug_of(url: str) -> str:
    return urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]


def hero_fields(html: str) -> dict[str, str | None]:
    """Read the RFA hero: declared status, application deadline and LOI date."""
    tree = HTMLParser(html)
    status_node = tree.css_first("span.ies-hero__status")
    deadline_node = tree.css_first("div.ies-hero__value-pair--deadline-date span.ies-hero__value")
    intent_node = tree.css_first("div.ies-hero__value-pair--intent-date span.ies-hero__value")
    heading = tree.css_first("h1.ies-hero__heading")
    return {
        "status": clean_text(status_node.text()) if status_node is not None else "",
        "deadline": clean_text(deadline_node.text()) if deadline_node is not None else "",
        "intent": clean_text(intent_node.text()) if intent_node is not None else "",
        "title": clean_text(heading.text()) if heading is not None else "",
    }


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit unknown-close mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


@register(SOURCE_KEY)
class IesEdConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        # Listing first: it is the only server-rendered enumeration of the open
        # RFAs. Then one sheet per card (the card itself carries no dates).
        try:
            final_url, html, content_type = await fetch_httpx_text(
                self.base_url,
                fallback_content_type="text/html",
                timeout_seconds=45,
                retries=1,
                playwright_fallback=False,
            )
        except Exception as exc:
            logger.warning("ies_fetch_failed", url=self.base_url, error=str(exc))
            return RawSourceResult(
                source_key=self.source_key,
                url=self.base_url,
                content="",
                content_type="text/html",
                metadata={"fetch_error": str(exc)},
            )
        details: dict[str, str] = {}
        for link in listing_links(html, final_url)[:MAX_DETAIL_PAGES]:
            try:
                _, detail_html, _ = await fetch_httpx_text(
                    link,
                    fallback_content_type="text/html",
                    timeout_seconds=45,
                    retries=1,
                    playwright_fallback=False,
                )
            except Exception as exc:  # one dead sheet never sinks the run
                logger.warning("ies_detail_failed", url=link, error=str(exc))
                continue
            details[link] = detail_html
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=html,
            content_type=content_type,
            metadata={"details": details},
        )

    def parse_html(
        self,
        html: str,
        page_url: str,
        details: dict[str, str] | None = None,
    ) -> list[OpportunityCandidate]:
        """Offline, testable parse of the funding cards plus their heroes."""
        sheets = details or {}
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, tuple[datetime | None, str]] = {}
        seen: set[str] = set()
        tree = HTMLParser(html)
        for card in tree.css("div.ies-dynamic-content__item--rfa"):
            heading = card.css_first("h3.ies-dynamic-content__heading")
            anchor = card.css_first("a.ies-callout-link[href]")
            if heading is None or anchor is None:
                continue
            official_url = urljoin(page_url, (anchor.attributes.get("href") or "").strip())
            if not is_rfa_url(official_url) or official_url in seen:
                continue
            title = clean_text(heading.text())
            if len(title) < 6:
                continue
            seen.add(official_url)
            summary_node = card.css_first("div.ies-dynamic-content__summary")
            card_summary = clean_text(summary_node.text()) if summary_node is not None else ""
            detail_html = sheets.get(official_url)
            if detail_html is None:
                authoritative[official_url] = (None, card_summary)
                candidates.append(
                    OpportunityCandidate(
                        title=title[:180],
                        entity=ENTITY,
                        country=COUNTRY,
                        official_url=official_url,
                        summary=card_summary[:700] or title,
                        categories=list(CATEGORIES),
                        topics=[SOURCE_KEY],
                        raw_text=f"{title}. {card_summary}"[:2500],
                        confidence_score=0.72,
                        external_id=slug_of(official_url),
                    )
                )
                continue
            hero = hero_fields(detail_html)
            if (hero.get("status") or "").strip().lower() == "closed":
                # The sheet declares itself closed: not an open call.
                continue
            deadline_day = parse_deadline(hero.get("deadline"))
            close_date = extract_close_date(deadline_day.isoformat()) if deadline_day else None
            hero_title = (hero.get("title") or "").strip()
            if len(hero_title) > 6:
                title = hero_title
            intent = (hero.get("intent") or "").strip()
            parts = [title or card_summary]
            if intent:
                parts.append(f"Letter of intent due: {intent}")
            if hero.get("deadline"):
                parts.append(f"Application deadline: {hero['deadline']}")
            summary = ". ".join(part.rstrip(".") for part in parts if part)
            authoritative[official_url] = (close_date, summary)
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=ENTITY,
                    country=COUNTRY,
                    official_url=official_url,
                    summary=summary[:700],
                    categories=list(CATEGORIES),
                    topics=[SOURCE_KEY],
                    raw_text=f"{title}. {card_summary}. {summary}"[:2500],
                    confidence_score=0.82,
                    close_date=close_date,
                    external_id=slug_of(official_url),
                )
            )
            if len(candidates) >= MAX_CANDIDATES:
                break
        filled = thin_fill_candidates(candidates)
        restored: list[OpportunityCandidate] = []
        for candidate in filled:
            # `thin_fill` may read the LOI or a "possible start date" out of
            # raw_text as a close. Only `Application deadline` decides.
            close_date, summary = authoritative.get(
                candidate.official_url, (None, candidate.summary)
            )
            candidate.close_date = close_date
            candidate.summary = summary[:700] if summary else candidate.summary
            restored.append(mark_close_unknown(candidate) if close_date is None else candidate)
        return restored

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        details = raw.metadata.get("details") if raw.metadata else None
        return self.parse_html(
            raw.content,
            raw.url,
            details if isinstance(details, dict) else None,
        )

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_rfa_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not an IES RFA sheet")
        return ValidationResult(ok=True)


def listing_links(html: str, page_url: str) -> list[str]:
    """RFA sheet links of a listing page, in document order, de-duplicated."""
    tree = HTMLParser(html)
    links: list[str] = []
    seen: set[str] = set()
    for card in tree.css("div.ies-dynamic-content__item--rfa"):
        anchor = card.css_first("a.ies-callout-link[href]")
        if anchor is None:
            continue
        url = urljoin(page_url, (anchor.attributes.get("href") or "").strip())
        if is_rfa_url(url) and url not in seen:
            seen.add(url)
            links.append(url)
    return links
