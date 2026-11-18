"""Grand Challenges Canada — open funding opportunities (international).

Fuente: ``https://www.grandchallenges.ca/apply-for-funding/``.
El listado propio vive en esa página y está partido en dos secciones
``h2``: **Current Opportunities** (abiertas) y **Past Opportunities**
(cerradas). Cada sección contiene tarjetas ``div.wp-block-group`` (tema
WordPress *corner-wrapper*) con el título en ``h3``, el plazo dentro de un
``p`` ("All proposals must be submitted via the Fluxx portal by December 8,
2026, at 2:00 p.m. ET") y el enlace a la ficha en
``/funding-opportunity/<slug>/``.

Solo la sección **Current** produce candidatos: la sección **Past** describe
el mismo tipo de tarjeta pero declara "We are no longer accepting applications
for this funding opportunity" y publica el cierre histórico ("Intake for Proof
of Concept applications closed on July 22, 2026 … moving the closing date to
August 12, 2026"), así que jamás debe emitir candidato.

Transporte y acceso (verificado en vivo, 2026-11-18): HTTP plano, 200
``text/html``, 141,3 KB. El apex ``grandchallenges.ca`` responde 301 al
``www`` (Cloudflare, sólo la cookie ``__cf_bm``); no hay challenge ni login.
``robots.txt`` legible (200, ``text/plain``, 527 bytes): los ``Disallow`` son
los del tema WordPress (``/wp-admin/``, ``/wp-includes/``,
``/wp-content/{plugins,cache,themes}``, ``/feed/``, ``/comments/``,
``*/trackback/``) y ``Allow: /wp-content/uploads/``; la página del listado no
está prohibida. Una sola petición por corrida.

Fechas: sólo la línea de plazo ("… by <mes> <día>, <año>") decide el
``close_date``. La página no publica fecha de apertura, y el "Deadline
extended." de la tarjeta es una etiqueta sin fecha propia: ``open_date`` queda
siempre en ``None``. Sin plazo parseable el candidato sale con
``close_date=None`` y la marca ``close-date-unknown`` — nunca la fecha de
publicación ni la de apertura. La fecha autoritativa se restaura **después**
de ``thin_fill_candidates``, que si no leería cualquier fecha del texto de la
tarjeta (incluida la del cierre histórico de la sección Past si el parser
llegara a mirarla).

``official_url`` es la ficha en ``grandchallenges.ca``. Los enlaces de
postulación al portal Fluxx (``gcc.fluxx.io``) son de terceros: no son URL de
la fuente ni entran en ``allowed_domains``.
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
    clean_text,
    normalize_text,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "grand-challenges-canada"
BASE_URL = "https://www.grandchallenges.ca/apply-for-funding/"
ENTITY = "Grand Challenges Canada"
COUNTRY = "Canada"
ALLOWED_DOMAINS = ("grandchallenges.ca", "www.grandchallenges.ca")
CATEGORIES = ["grants", "health", "climate", "innovation", "international"]

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown -- la tarjeta de esta convocatoria "
    "no publica un plazo; verificar en la ficha oficial]"
)

# Ficha de la convocatoria dentro del propio dominio WordPress
# (``/funding-opportunity-<slug>/``: un solo segmento, no un subdirectorio).
DETAIL_PATH_RE = re.compile(r"^/funding-opportunity-[a-z0-9-]+/?$", re.IGNORECASE)

CURRENT_SECTION = "current opportunities"
PAST_SECTION = "past opportunities"

MAX_CANDIDATES = 10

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

# "… submitted via the Fluxx portal by December 8, 2026, at 2:00 p.m. ET"
_DEADLINE_RE = re.compile(
    r"\bby\s+([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})",
    re.IGNORECASE,
)
# "… by 8 December 2026" (misma etiqueta, orden día-mes)
_DEADLINE_DAY_FIRST_RE = re.compile(
    r"\bby\s+(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]{3,9})\.?,?\s+(\d{4})",
    re.IGNORECASE,
)


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit unknown-close mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


def is_detail_url(url: str) -> bool:
    """True when *url* is a Grand Challenges Canada funding-opportunity page."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return bool(DETAIL_PATH_RE.match(parsed.path))


def parse_deadline(value: str | None) -> datetime | None:
    """Parse the labelled submission deadline ("… by December 8, 2026").

    Only the ``by <date>`` phrase counts. Any other date in the card ("Deadline
    extended on July 22, 2026", a publication date) is not a close date, so
    nothing is returned for it.
    """
    text = clean_text(value)
    if not text:
        return None
    match = _DEADLINE_RE.search(text)
    if match is not None:
        month = _MONTHS.get(match.group(1)[:3].lower())
        if month is not None:
            try:
                return datetime(int(match.group(3)), month, int(match.group(2)))
            except ValueError:
                return None
    match = _DEADLINE_DAY_FIRST_RE.search(text)
    if match is not None:
        month = _MONTHS.get(match.group(2)[:3].lower())
        if month is not None:
            try:
                return datetime(int(match.group(3)), month, int(match.group(1)))
            except ValueError:
                return None
    return None


def _card_text(card: LexborNode) -> str:
    """Card body without the image column, one paragraph per line."""
    parts: list[str] = []
    for node in card.css("h3, p"):
        value = clean_text(node.text())
        if value:
            parts.append(value)
    return " · ".join(parts)


def _card_detail(card: LexborNode, page_url: str) -> str:
    """Absolute official URL of the card, or '' when it has no own sheet."""
    for anchor in card.css("a[href]"):
        href = (anchor.attributes.get("href") or "").strip()
        if not href:
            continue
        absolute = urljoin(page_url, href)
        if is_detail_url(absolute):
            return absolute
    return ""


def _section_titles(tree: HTMLParser) -> list[tuple[str, LexborNode]]:
    """Return [(section, card)] in document order for the h2-delimited cards.

    ``selectolax`` returns a union selector in document order, which is what
    lets a single pass keep the Current/Past boundary.
    """
    items: list[tuple[str, LexborNode]] = []
    section = ""
    for node in tree.css("h2.wp-block-heading, div.wp-block-group"):
        if node.tag == "h2":
            heading = normalize_text(node.text())
            if CURRENT_SECTION in heading:
                section = "current"
            elif PAST_SECTION in heading:
                section = "past"
            else:
                section = ""
            continue
        items.append((section, node))
    return items


@register(SOURCE_KEY)
class GrandChallengesCanadaConnector:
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
            logger.warning(
                "grand_challenges_canada_fetch_failed", url=self.base_url, error=str(exc)
            )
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
        """Offline, testable parse of the "Current Opportunities" section."""
        tree = HTMLParser(html)
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, datetime | None] = {}
        seen: set[str] = set()
        for section, card in _section_titles(tree):
            if section != "current":
                # "Past Opportunities" = mismo markup con "We are no longer
                # accepting applications": nunca produce candidato.
                continue
            official_url = _card_detail(card, page_url)
            if not official_url or official_url in seen:
                continue
            heading = card.css_first("h3")
            title = clean_text(heading.text() if heading is not None else "")
            if len(title) < 8:
                continue
            seen.add(official_url)
            body = _card_text(card)
            close_date = parse_deadline(body)
            authoritative[official_url] = close_date
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=ENTITY,
                    country=COUNTRY,
                    official_url=official_url,
                    language="en",
                    summary=body[:700] or title,
                    categories=list(CATEGORIES),
                    topics=[SOURCE_KEY],
                    raw_text=f"{title}. {body}"[:2500],
                    confidence_score=0.75,
                    close_date=close_date,
                    external_id=urlparse(official_url)
                    .path.rstrip("/")
                    .rsplit("/", 1)[-1]
                    .removeprefix("funding-opportunity-"),
                )
            )
            if len(candidates) >= MAX_CANDIDATES:
                break
        filled = thin_fill_candidates(candidates)
        restored: list[OpportunityCandidate] = []
        for candidate in filled:
            close_date = authoritative.get(candidate.official_url)
            # `thin_fill` reads every date in the card text (the intake history
            # of a closed round included). Only the labelled deadline decides,
            # and the page publishes no opening date at all.
            candidate.open_date = None
            candidate.close_date = close_date
            restored.append(mark_close_unknown(candidate) if close_date is None else candidate)
        if not restored:
            logger.warning("grand_challenges_canada_no_candidates", url=page_url)
        return restored

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_html(raw.content, raw.url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(
                ok=False, reason="URL is not a Grand Challenges Canada funding opportunity"
            )
        return ValidationResult(ok=True)
