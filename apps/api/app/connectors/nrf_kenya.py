"""NRF Kenya — National Research Fund (grants and calls).

Fuente: ``https://www.nrf.go.ke/category/grants-and-calls/feed/`` — feed RSS 2.0
de la categoría "Grants and Calls" del sitio WordPress. Cada ``<item>`` trae
``title``, ``link``, ``pubDate`` y el cuerpo HTML en ``content:encoded``, donde
las convocatorias publican su plazo ("**Deadline:** Friday, 6th March 2026",
"Deadline: 31 August 2026", "the deadline for applications is 2 September
2026").

Transporte (verificado en vivo, 2026-11-17): 200, ``application/rss+xml``,
70,2 KB, 10 ítems. Se probaron antes ``/calls/`` (404) y
``/category/grants-and-calls/`` (200, pero el listado no publica plazos: sólo
títulos y enlaces), así que el feed es el transporte correcto.

``robots.txt`` legible (200, 114 bytes): ``Disallow: /wp-admin/`` con
``Allow: /wp-admin/admin-ajax.php``; el feed y los posts no están cubiertos.

Fechas: el extractor compartido no reconoce ni el día de la semana ni el
ordinal inglés ("Friday, 6th March 2026"), así que el conector los normaliza
determinísticamente antes de llamar a ``extract_close_date`` con la etiqueta
"Deadline:". Sólo la **primera** etiqueta de plazo del ítem alimenta
``close_date``; las entradas que enumeran varias oportunidades no prestan una
fecha más lejana como si fuera la suya. Sin etiqueta de plazo, ``close_date``
queda en ``None`` con la marca ``close-date-unknown``.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ElementTree
from datetime import datetime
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

SOURCE_KEY = "nrf-kenya"
BASE_URL = "https://www.nrf.go.ke/category/grants-and-calls/feed/"
ENTITY = "National Research Fund (NRF), Kenya"
COUNTRY = "Kenya"
ALLOWED_DOMAINS = ("nrf.go.ke", "www.nrf.go.ke")
CATEGORIES = ["grants", "research", "kenya"]

# Entrada del sitio: https://www.nrf.go.ke/<slug>/. Las rutas de WordPress
# (category, tag, author, feed, wp-json) quedan fuera.
DETAIL_PATH_RE = re.compile(r"^/[a-z0-9][a-z0-9-]*/?$")
RESERVED_SLUGS = frozenset(
    {
        "category",
        "tag",
        "author",
        "feed",
        "wp-json",
        "wp-admin",
        "wp-content",
        "wp-includes",
        "search",
        "events",
        "careers",
        "faqs",
        "contact-us",
    }
)

_CONTENT_NS = "{http://purl.org/rss/1.0/modules/content/}encoded"

# Etiquetas de plazo que publica el sitio antes del día de cierre. El bloque de
# contenido viene como HTML pegado ("…System<strong>Deadline:</strong> Friday…")
# y, aun separando nodos con un espacio, el texto anterior puede quedar unido a la
# etiqueta: por eso no se exige un ``\b`` delante.
_LABEL_RE = re.compile(
    r"(?i)(deadline|closing\s+dates?|submission\s+deadline|applications?\s+close[sd]?"
    r"(?:\s+on)?|applications?\s+deadline)\b\s*[:\-]?\s*"
)
# Envoltorios que el extractor compartido no conoce: día de la semana y ordinal.
_WEEKDAY_RE = re.compile(
    r"(?i)\b(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b,?\s*"
)
_ORDINAL_RE = re.compile(r"(\d{1,2})(?:st|nd|rd|th)\b")

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown -- la entrada no publica un plazo "
    "reconocible; verificar en el anuncio oficial]"
)

MAX_CANDIDATES = 20


def is_detail_url(url: str) -> bool:
    """True when *url* is an NRF announcement page (single slug, not a WP route)."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    if not DETAIL_PATH_RE.match(parsed.path):
        return False
    return parsed.path.strip("/").lower() not in RESERVED_SLUGS


def normalize_deadline_text(text: str) -> str:
    """Drop weekday and ordinal wrappers so a shared extractor can read the day."""
    return _ORDINAL_RE.sub(r"\1", _WEEKDAY_RE.sub("", text))


def deadline_segment(text: str) -> str:
    """Return ``"Deadline: <tail>"`` for the first labelled deadline of *text*.

    Enumerable posts ("Royal Society Funding Opportunities") list several
    partner deadlines in one block; sólo la primera etiqueta se usa, que es la
    del plazo que el anuncio encabeza.
    """
    value = clean_text(text)
    if not value:
        return ""
    match = _LABEL_RE.search(value)
    if not match:
        return ""
    tail = normalize_deadline_text(value[match.end() : match.end() + 120])
    return f"Deadline: {tail}".strip()


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit unknown-close mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


def slug_of(url: str) -> str:
    return urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]


def feed_items(xml_text: str) -> list[dict[str, str]]:
    """Return ``title/link/pubDate/body`` for every RSS ``<item>``."""
    try:
        root = ElementTree.fromstring(xml_text)
    except ElementTree.ParseError as exc:
        logger.warning("nrf_feed_parse_failed", error=str(exc))
        return []
    items: list[dict[str, str]] = []
    for item in root.findall(".//item"):
        body = item.findtext(_CONTENT_NS) or item.findtext("description") or ""
        items.append(
            {
                "title": clean_text(item.findtext("title") or ""),
                "link": (item.findtext("link") or "").strip(),
                "pubDate": (item.findtext("pubDate") or "").strip(),
                "body": body,
            }
        )
    return items


def body_text(html: str) -> str:
    """Visible text of one feed entry (script/style stripped).

    ``separator=" "`` es necesario: el cuerpo es HTML de WordPress con el texto
    partido en ``<strong>``/``<br>``, y sin separador quedaria "SystemDeadline".
    """
    if not html:
        return ""
    tree = HTMLParser(html)
    for node in tree.css("script, style"):
        node.decompose()
    root = tree.body or tree.root
    if root is None:
        return clean_text(html)
    return clean_text(root.text(separator=" "))


@register(SOURCE_KEY)
class NrfKenyaConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        final_url, feed, content_type = await fetch_httpx_text(
            self.base_url,
            fallback_content_type="application/rss+xml",
            timeout_seconds=30,
            retries=2,
            playwright_fallback=False,
        )
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=feed,
            content_type=content_type,
        )

    def parse_feed(self, xml_text: str, page_url: str) -> list[OpportunityCandidate]:
        """Offline, testable parse of the category feed."""
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, tuple[datetime | None, datetime | None]] = {}
        seen: set[str] = set()
        for item in feed_items(xml_text)[:MAX_CANDIDATES]:
            official_url = item["link"]
            if not is_detail_url(official_url) or official_url in seen:
                continue
            title = item["title"]
            if len(title) < 5:
                continue
            seen.add(official_url)
            text = body_text(item["body"])
            segment = deadline_segment(text)
            close_date = extract_close_date(segment) if segment else None
            summary = text[:700] or title
            authoritative[official_url] = (None, close_date)
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=ENTITY,
                    country=COUNTRY,
                    official_url=official_url,
                    summary=summary,
                    categories=list(CATEGORIES),
                    topics=[SOURCE_KEY],
                    raw_text=text[:2500] or title,
                    confidence_score=0.74,
                    # `pubDate` is the announcement date, never the deadline.
                    open_date=None,
                    close_date=close_date,
                    external_id=slug_of(official_url),
                )
            )
        filled = thin_fill_candidates(candidates)
        restored: list[OpportunityCandidate] = []
        for candidate in filled:
            # `thin_fill` never decides a date this connector did not read from
            # its own deadline label: an entry without one stays None (+ mark).
            open_date, close_date = authoritative.get(candidate.official_url, (None, None))
            candidate.open_date = open_date
            candidate.close_date = close_date
            restored.append(mark_close_unknown(candidate) if close_date is None else candidate)
        return restored

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_feed(raw.content, raw.url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not an NRF announcement")
        return ValidationResult(ok=True)
