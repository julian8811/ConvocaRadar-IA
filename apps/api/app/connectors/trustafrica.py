"""TrustAfrica — call for proposals (Africa).

Fuente: ``https://trustafrica.org/proposals/``. Sitio WordPress con el listado
del CPT ``proposals`` renderizado por Divi Machine: un
``div.grid-col.dmach-grid-item`` por llamado con el título en
``h2.entry-title``, el extracto en un ``p`` y el enlace al
``/proposals/<slug>/``. **El listado no publica fechas**: el plazo vive en el
cuerpo de la ficha, así que el conector pide cada ficha.

Transporte (verificado en vivo, 2026-11-18): listado 200 ``text/html``,
605,8 KB, 5 propuestas y ``data-max-page="1"`` (una sola página); fichas 200,
497-528 KB. ``robots.txt`` legible (200, 163 bytes): sólo ``/wp-admin/``
bloqueado. HTTP plano, sin WAF. Presupuesto: 1 listado + hasta
``MAX_DETAIL_FETCHES`` fichas por corrida.

La REST API de WordPress está **restringida** en este host
(``/wp-json/wp/v2/types`` → 401 ``itsec_rest_api_access_restricted``), así que
el listado HTML es la única vía.

Fechas: sólo el plazo **etiquetado** en la ficha alimenta ``close_date``, p. ej.
"The deadline for the applications is April 30, 2026" o "The deadline for
abstract submission is Friday, 16 June 2023". La fecha de publicación del post
("by fatoumata | Apr 7, 2026") se documenta y jamás se promueve a cierre: sin
plazo etiquetado el candidato sale con ``close_date=None`` y la marca
``close-date-unknown``. La fecha autoritativa se restaura **después** de
``thin_fill_candidates`` (aquí es donde más muerde: el byline está en la misma
línea que el título).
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
    fetch_httpx_text,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "trustafrica"
BASE_URL = "https://trustafrica.org/proposals/"
ENTITY = "TrustAfrica"
COUNTRY = "Africa"
ALLOWED_DOMAINS = ("trustafrica.org", "www.trustafrica.org")
CATEGORIES = ["grants", "africa", "civil-society", "democracy", "philanthropy"]

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown -- la ficha no publica un plazo "
    "etiquetado; verificar en el documento de la convocatoria]"
)

DETAIL_PATH_RE = re.compile(r"^/proposals/[a-z0-9-]+/?$", re.IGNORECASE)

MAX_DETAIL_FETCHES = 10
DETAIL_TIMEOUT_SECONDS = 30

# "The deadline for the applications is April 30, 2026" /
# "The deadline for abstract submission is Friday, 16 June 2023".
# Acotado a 90 caracteres entre la etiqueta y el verbo para no arrastrar
# fechas de otro párrafo.
_DEADLINE_LABEL_RE = re.compile(
    r"deadline[^.;]{0,90}?(?:\bis\b|\bof\b|:)\s*([A-Za-z0-9 ,./-]{6,40})",
    re.IGNORECASE,
)
_LEADING_DAY_NAME_RE = re.compile(
    r"^(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)\s*,?\s*",
    re.IGNORECASE,
)

# "16 June 2023": día primero, mes en inglés. `extract_close_date` cubre
# "April 30, 2026" (mes primero) pero no esta forma, y el plazo de una sesión
# de conferencia llega así.
_DAY_MONTH_YEAR_RE = re.compile(r"(\d{1,2})\s+([A-Za-z]{3,9})\.?\s+(\d{4})")
_ENGLISH_MONTHS = {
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


def _parse_labelled_date(value: str) -> datetime | None:
    """Shared extractor first, then the day-first English shape this site uses."""
    parsed = extract_close_date(value)
    if parsed is not None:
        return parsed
    match = _DAY_MONTH_YEAR_RE.search(value)
    if match is None:
        return None
    month = _ENGLISH_MONTHS.get(match.group(2)[:3].lower())
    if month is None:
        return None
    try:
        return datetime(int(match.group(3)), month, int(match.group(1)))
    except ValueError:
        return None


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit unknown-close mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


def is_call_url(url: str) -> bool:
    """True when *url* is a TrustAfrica call-for-proposals page."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return bool(DETAIL_PATH_RE.match(parsed.path))


def parse_deadline(html: str) -> datetime | None:
    """Read the labelled deadline of a ficha (never the publication byline)."""
    if not html:
        return None
    tree = HTMLParser(html)
    for node in tree.css("script,style"):
        node.decompose()
    text = clean_text(tree.text())
    for match in _DEADLINE_LABEL_RE.finditer(text):
        candidate = _LEADING_DAY_NAME_RE.sub("", match.group(1)).strip(" .,:;-")
        parsed = _parse_labelled_date(candidate)
        if parsed is not None:
            return parsed
    return None


def listing_items(html: str, page_url: str) -> list[tuple[str, str, str]]:
    """Return (title, url, summary) for every proposal card of the listing."""
    tree = HTMLParser(html or "")
    items: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for card in tree.css("div.dmach-grid-item"):
        title_node = card.css_first("h2.entry-title") or card.css_first("h2")
        if title_node is None:
            continue
        official_url = ""
        for anchor in card.css("a[href]"):
            href = (anchor.attributes.get("href") or "").strip()
            if not href:
                continue
            absolute = urljoin(page_url, href)
            if is_call_url(absolute):
                official_url = absolute
                break
        if not official_url or official_url in seen:
            continue
        title = clean_text(title_node.text())
        if len(title) < 8:
            continue
        seen.add(official_url)
        summary = ""
        for paragraph in card.css("div.et_pb_module_inner p"):
            text = clean_text(paragraph.text())
            if len(text) > len(summary):
                summary = text
        items.append((title, official_url, summary))
    return items


@register(SOURCE_KEY)
class TrustAfricaCallsConnector:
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
            logger.warning("trustafrica_fetch_failed", url=self.base_url, error=str(exc))
            return RawSourceResult(
                source_key=self.source_key,
                url=self.base_url,
                content="",
                content_type="text/html",
                metadata={"fetch_error": str(exc)},
            )
        detail_pages: dict[str, str] = {}
        for _title, official_url, _summary in listing_items(html, final_url)[:MAX_DETAIL_FETCHES]:
            try:
                _url, detail_html, _ct = await fetch_httpx_text(
                    official_url,
                    fallback_content_type="text/html",
                    timeout_seconds=DETAIL_TIMEOUT_SECONDS,
                    retries=1,
                    playwright_fallback=False,
                )
            except Exception as exc:  # one dead ficha never sinks the run
                logger.warning("trustafrica_detail_failed", url=official_url, error=str(exc))
                continue
            detail_pages[official_url] = detail_html
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=html,
            content_type=content_type,
            metadata={"detail_pages": detail_pages},
        )

    def parse_html(
        self,
        listing_html: str,
        page_url: str,
        detail_pages: dict[str, str] | None = None,
    ) -> list[OpportunityCandidate]:
        """Offline, testable parse of the listing plus its fichas."""
        details = detail_pages or {}
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, datetime | None] = {}
        for title, official_url, summary in listing_items(listing_html, page_url):
            detail_html = details.get(official_url) or ""
            close_date = parse_deadline(detail_html) if detail_html else None
            authoritative[official_url] = close_date
            body = summary
            if detail_html:
                tree = HTMLParser(detail_html)
                for node in tree.css("script,style,nav,footer"):
                    node.decompose()
                body = clean_text(tree.text())[:700] or summary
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
                    raw_text=f"{title}. {summary}. {body}"[:2500],
                    confidence_score=0.78,
                    close_date=close_date,
                    external_id=urlparse(official_url).path.strip("/").rsplit("/", 1)[-1],
                )
            )
        filled = thin_fill_candidates(candidates)
        restored: list[OpportunityCandidate] = []
        for candidate in filled:
            # El byline del post ("by fatoumata | Apr 7, 2026") y cualquier otra
            # fecha del cuerpo se documentan, no deciden.
            close_date = authoritative.get(candidate.official_url)
            candidate.open_date = None
            candidate.close_date = close_date
            restored.append(mark_close_unknown(candidate) if close_date is None else candidate)
        if not restored:
            logger.warning("trustafrica_no_candidates", url=page_url)
        return restored

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        detail_pages = raw.metadata.get("detail_pages") if raw.metadata else None
        return self.parse_html(
            raw.content,
            raw.url,
            detail_pages if isinstance(detail_pages, dict) else None,
        )

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_call_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not a TrustAfrica proposal page")
        return ValidationResult(ok=True)
