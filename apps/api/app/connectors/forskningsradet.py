"""Forskningsrådet — Research Council of Norway (calls for proposals).

Fuente: ``https://www.forskningsradet.no/en/call-for-proposals/`` — listado HTML
servido (sin JS) con una tarjeta ``div.proposal`` por convocatoria. La fecha de
cierre va en ``div.proposal--date``: la etiqueta ``div.proposal--date-label``
("Application deadline", a veces con sufijo "1"/"2" por fase) y dos ``<time>``,
la primera con día y mes (``20 Jan``) y la segunda con el año (``2027``). El
título y el enlace real viven en ``a.proposal--link``.

Transporte (verificado en vivo, 2026-11-17): 200, 214,8 KB, 33 tarjetas. Se
probaron antes ``/en/calls/``, ``/en/funding/`` y ``/en/rss/``: 404. La portada
apunta al listado correcto.

``robots.txt`` legible (200, 96 bytes): prohíbe ``/episerver/``, ``/EPIserver``,
``/utils/`` y ``*/Download``; el listado no está cubierto.

Fechas: sólo la etiqueta de plazo alimenta ``close_date``. Las tarjetas con
``Open-ended`` (sin plazo) y las que no publican fecha alguna salen con
``close_date=None`` y la marca ``close-date-unknown``. Las tarjetas cuyo estado
dice "See Result" ya cerraron y no producen candidato; el resto (``Apply now``,
``Planned``) sí. El "Preproposal"/"Full proposal" del bloque de metadatos se
documenta en el resumen pero nunca se usa como cierre: la tarjeta ya declara su
propio plazo.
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

SOURCE_KEY = "forskningsradet-norway"
BASE_URL = "https://www.forskningsradet.no/en/call-for-proposals/"
ENTITY = "Research Council of Norway (Forskningsrådet)"
COUNTRY = "Norway"
ALLOWED_DOMAINS = ("forskningsradet.no", "www.forskningsradet.no")
CATEGORIES = ["grants", "research", "norway"]

# Ficha de convocatoria: /en/call-for-proposals/<año-o-programa>/<slug>/.
# El listado, las noticias (/en/news/) y los eventos quedan fuera del path.
DETAIL_PATH_RE = re.compile(r"^/en/call-for-proposals/[^/]+/[^/]+/?$")

# Estado de la tarjeta cuyo resultado ya se publicó: la convocatoria está cerrada.
CLOSED_STATUS_MARKERS = ("see result",)

# Etiqueta del plazo. El sitio añade sufijos de fase ("Application deadline 2").
DEADLINE_LABEL = "application deadline"

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown -- la tarjeta no publica día de "
    "cierre (convocatoria abierta o sin plazo); verificar en la ficha oficial]"
)

MAX_CANDIDATES = 60

_EN_MONTHS = {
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
_DAY_MONTH_RE = re.compile(r"^(\d{1,2})\s*([A-Za-z]{3,9})\.?$")


def is_detail_url(url: str) -> bool:
    """True when *url* is a call sheet under /en/call-for-proposals/."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return bool(DETAIL_PATH_RE.match(parsed.path))


def iso_day(day_month: str, year: str) -> str | None:
    """Combine the card's ``20 Jan`` + ``2027`` into ``2027-01-20``.

    El sitio separa día/mes y año en dos ``<time>``: unirlos es normalización
    determinista, y sólo después ``extract_close_date`` decide.
    """
    dm = _DAY_MONTH_RE.match(clean_text(day_month))
    if not dm:
        return None
    month = _EN_MONTHS.get(dm.group(2).lower()[:3])
    year_text = clean_text(year)
    if month is None or not re.fullmatch(r"\d{4}", year_text):
        return None
    return f"{year_text}-{month:02d}-{int(dm.group(1)):02d}"


def card_close_date(card) -> datetime | None:
    """Deadline of one card, or ``None`` when the card publishes none.

    ``Open-ended``/``Closed``/empty values and any label that is not the
    application deadline produce ``None``: the connector never promotes the
    publication or the preproposal date to close date.
    """
    date_box = card.css_first("div.proposal--date")
    if date_box is None:
        return None
    label_node = date_box.css_first("div.proposal--date-label")
    label = clean_text(label_node.text()) if label_node is not None else ""
    if not label.lower().startswith(DEADLINE_LABEL):
        return None
    stamps = [clean_text(node.attributes.get("datetime") or "") for node in date_box.css("time")]
    if len(stamps) < 2:
        return None
    iso = iso_day(stamps[0], stamps[1])
    if not iso:
        return None
    return extract_close_date(f"Deadline: {iso}")


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit unknown-close mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


def slug_of(url: str) -> str:
    return urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]


def metadata_pairs(card) -> list[str]:
    """``dt``/``dd`` pairs of the card ("Preproposal", "Full proposal", …)."""
    pairs: list[str] = []
    for item in card.css("div.metadata--item"):
        label_node = item.css_first("dt")
        value_node = item.css_first("dd")
        if label_node is None or value_node is None:
            continue
        label = clean_text(label_node.text())
        value = clean_text(value_node.text())
        if label and value:
            pairs.append(f"{label} {value}")
    return pairs


@register(SOURCE_KEY)
class ForskningsradetNorwayConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        final_url, content, content_type = await fetch_httpx_text(
            self.base_url,
            fallback_content_type="text/html",
            timeout_seconds=30,
            retries=2,
            playwright_fallback=False,
        )
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=content,
            content_type=content_type,
        )

    def parse_html(self, html: str, page_url: str) -> list[OpportunityCandidate]:
        """Offline, testable parse of the calls-for-proposals listing."""
        tree = HTMLParser(html)
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, tuple[datetime | None, datetime | None]] = {}
        seen: set[str] = set()
        for card in tree.css("div.proposal"):
            anchor = card.css_first("a.proposal--link[href]")
            if anchor is None:
                continue
            href = (anchor.attributes.get("href") or "").strip()
            if not href:
                continue
            official_url = urljoin(page_url, href)
            if not is_detail_url(official_url) or official_url in seen:
                continue
            status_node = card.css_first("div.status")
            status = clean_text(status_node.text()).lower() if status_node is not None else ""
            if any(marker in status for marker in CLOSED_STATUS_MARKERS):
                continue
            title_node = card.css_first("h2.proposal--title")
            title = clean_text((title_node or anchor).text())
            if len(title) < 5:
                continue
            seen.add(official_url)
            close_date = card_close_date(card)
            text_node = card.css_first("p.proposal--text")
            description = clean_text(text_node.text()) if text_node is not None else ""
            details = metadata_pairs(card)
            summary = " · ".join(part for part in (description, *details) if part)
            authoritative[official_url] = (None, close_date)
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=ENTITY,
                    country=COUNTRY,
                    official_url=official_url,
                    summary=(summary or clean_text(card.text()))[:700],
                    categories=list(CATEGORIES),
                    topics=[SOURCE_KEY],
                    raw_text=clean_text(card.text())[:2500],
                    confidence_score=0.76,
                    close_date=close_date,
                    external_id=slug_of(official_url),
                )
            )
            if len(candidates) >= MAX_CANDIDATES:
                break
        filled = thin_fill_candidates(candidates)
        restored: list[OpportunityCandidate] = []
        for candidate in filled:
            # `thin_fill` never decides a date this connector did not read from
            # its own deadline cell: a card without one stays None (+ mark).
            open_date, close_date = authoritative.get(candidate.official_url, (None, None))
            candidate.open_date = open_date
            candidate.close_date = close_date
            restored.append(mark_close_unknown(candidate) if close_date is None else candidate)
        return restored

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_html(raw.content, raw.url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not a Forskningsrådet call sheet")
        return ValidationResult(ok=True)
