"""Africa CDC — opportunities archive (procurement and consultancy calls).

Fuente: ``https://africacdc.org/opportunity/``. El sitio WordPress (tema con
Elementor) publica cada convocatoria como un ``article.post`` cuyo
``h2.entry-title > a`` apunta a ``/opportunity/<slug>/`` y cuyo excerpt es el
**primer párrafo del pliego, truncado por el propio sitio**. El listado está
paginado (``/opportunity/page/2/``) y va de lo más nuevo a lo más viejo.

Medición en vivo (2026-11-18): HTTP plano, 200 ``text/html``, 141.093 bytes,
**10 candidatos** en la página 1 y **1 con ``close_date``** (APPM framework
agreement, ``SUBMISSION DEADLINE: 9 December 2026, 15:00 EAT``). Una sola
petición por corrida: la paginación es el archivo histórico (más viejo = ya
cerrado), así que no se recorre.

``robots.txt`` legible (200, ``text/plain``, 171 bytes, bloque Yoast):
``Disallow:`` vacío, sin ``Crawl-delay``; el listado y las fichas no están
prohibidos.

Fechas: **sólo** una etiqueta de plazo cuenta como cierre — ``SUBMISSION
DEADLINE``, ``CLOSING DATE``, ``DEADLINE FOR SUBMISSION``, ``SUBMISSION OF
BIDS/PROPOSALS``, ``BIDS DUE``. El excerpt truncado suele no traerla, y muchas
fichas publican en su lugar ``ISSUED ON: 11 November 2026`` o ``Date of Issue:
07 August 2026``: esas son fechas de **emisión**, ni de cierre ni de apertura,
así que no producen ``close_date``. Sin etiqueta de plazo el candidato sale con
``close_date=None`` y la marca ``close-date-unknown``. La fecha autoritativa se
restaura **después** de ``thin_fill_candidates``, que si no tomaría cualquier
fecha del excerpt (la de emisión incluida); ``open_date`` queda siempre en
``None`` por la misma razón: la página no publica apertura, sólo emisión.

``official_url`` es la ficha en ``africacdc.org``. Los pliegos se descargan
como PDF del mismo host (``/wp-content/uploads/...``); el enlace de descarga no
es la ficha y no entra en ``allowed_domains`` como host distinto.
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
    parse_date_text,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "africacdc"
BASE_URL = "https://africacdc.org/opportunity/"
ENTITY = "Africa CDC"
COUNTRY = "African Union"
ALLOWED_DOMAINS = ("africacdc.org", "www.africacdc.org")
CATEGORIES = ["grants", "procurement", "tenders", "health", "africa"]

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown -- el listado de Africa CDC publica "
    "sólo la fecha de emisión de este pliego; verificar el plazo en la ficha oficial]"
)

# Ficha de la convocatoria: un solo segmento bajo /opportunity/
# (`/opportunity/page/2/` tiene dos y por eso no matchea).
DETAIL_PATH_RE = re.compile(r"^/opportunity/[a-z0-9-]+/?$", re.IGNORECASE)

MAX_CANDIDATES = 10

# Alternativa de forma de fecha, sin anclarla a un orden día/mes fijo.
_DATE_TOKEN = (
    r"(\d{1,2}(?:st|nd|rd|th)?[\s-]+[A-Za-z]{3,9},?[\s-]+\d{4}"
    r"|[A-Za-z]{3,9}\.?\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{4}"
    r"|\d{1,2}[/-]\d{1,2}[/-]\d{4}"
    r"|\d{4}-\d{2}-\d{2})"
)

# Etiquetas de plazo. "ISSUED ON", "Date of Issue" y "Published" quedan fuera
# a propósito: son fechas de emisión, no de cierre.
_DEADLINE_RE = re.compile(
    rf"\b(?:SUBMISSION\s+DEADLINE|CLOSING\s+DATE|DEADLINE\s+FOR\s+SUBMISSION"
    rf"|SUBMISSION\s+OF\s+(?:BIDS?|PROPOSALS?)|BIDS?\s+DUE)\b\s*[:\-\u2013]?\s*"
    # El dia de la semana delante de la fecha ("Friday, 9 December 2026").
    rf"(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)[A-Za-z]*\.?,?\s+)?{_DATE_TOKEN}",
    re.IGNORECASE,
)


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit unknown-close mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


def is_detail_url(url: str) -> bool:
    """True when *url* is an Africa CDC ``/opportunity/<slug>/`` sheet."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return bool(DETAIL_PATH_RE.match(parsed.path))


def parse_submission_deadline(value: str | None) -> datetime | None:
    """Parse the labelled deadline of a notice.

    Only a labelled deadline counts. ``ISSUED ON: 11 November 2026`` and
    ``Date of Issue: 07 August 2026`` describe when the notice was published,
    not when it closes, so nothing is returned for them.
    """
    text = clean_text(value)
    if not text:
        return None
    match = _DEADLINE_RE.search(text)
    if match is None:
        return None
    return parse_date_text(match.group(1))


def _excerpt(article: LexborNode) -> str:
    """First paragraph of the notice, as served (already truncated by the site)."""
    paragraph = article.css_first("p")
    return clean_text(paragraph.text() if paragraph is not None else "")


def _article_link(article: LexborNode, page_url: str) -> tuple[str, str]:
    """``(absolute sheet URL, title)`` for one ``article.post``."""
    anchor = article.css_first("h2.entry-title a") or article.css_first("a[href]")
    if anchor is None:
        return "", ""
    href = (anchor.attributes.get("href") or "").strip()
    title = clean_text(anchor.text())
    if not href:
        return "", ""
    absolute = urljoin(page_url, href)
    if not is_detail_url(absolute):
        return "", ""
    return absolute, title


@register(SOURCE_KEY)
class AfricaCdcOpportunitiesConnector:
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
            logger.warning("africacdc_fetch_failed", url=self.base_url, error=str(exc))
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
        """Offline, testable parse of the first page of the opportunities archive."""
        tree = HTMLParser(html)
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, datetime | None] = {}
        seen: set[str] = set()
        for article in tree.css("article.post"):
            official_url, title = _article_link(article, page_url)
            if not official_url or official_url in seen or len(title) < 8:
                continue
            seen.add(official_url)
            body = _excerpt(article)
            close_date = parse_submission_deadline(body)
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
                    confidence_score=0.7,
                    close_date=close_date,
                    external_id=urlparse(official_url).path.rstrip("/").rsplit("/", 1)[-1],
                )
            )
            if len(candidates) >= MAX_CANDIDATES:
                break
        filled = thin_fill_candidates(candidates)
        restored: list[OpportunityCandidate] = []
        for candidate in filled:
            close_date = authoritative.get(candidate.official_url)
            # `thin_fill` lee cualquier fecha del excerpt: la de emisión
            # ("ISSUED ON: 11 November 2026") se colaría como cierre y como
            # apertura. Sólo la etiqueta de plazo decide el cierre, y la página
            # no publica apertura en ningún formato.
            candidate.open_date = None
            candidate.close_date = close_date
            restored.append(mark_close_unknown(candidate) if close_date is None else candidate)
        if not restored:
            logger.warning("africacdc_no_candidates", url=page_url)
        return restored

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_html(raw.content, raw.url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not an Africa CDC opportunity sheet")
        return ValidationResult(ok=True)
