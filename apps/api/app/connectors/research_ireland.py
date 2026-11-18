"""Research Ireland — Irish research funding agency.

Fuente: ``https://www.researchireland.ie/funding/`` — página Next.js con el HTML
renderizado en servidor. Trae tres tabpanels (``#tabpanel-open``,
``#tabpanel-upcoming``, ``#tabpanel-closed``); el conector lee **sólo** el de
convocatorias abiertas. Cada tarjeta es un ``div.w-full`` con
``span.status`` ("Open"), el título en ``h3``, el enlace a la ficha en
``a.btn[href]`` y un bloque "Deadline" con el día de cierre en texto
("Deadline: 11th January 2027, 13:00 (Irish local time)").

Transporte (verificado en vivo, 2026-11-17): 200, 212,0 KB, 8 convocatorias en
el panel *Open*. Una sola petición: el día de cierre ya está en el listado, así
que no se piden fichas. El ``sitemap.xml`` del ``robots.txt`` se probó como vía
alternativa y se descarta (no distingue estado ni plazo).

``robots.txt`` legible (200, 158 bytes): ``Allow: /`` con ``Disallow`` de
``/_next/``, ``/api/``, ``/*_rsc=`` y ``/*__next._index.txt``; ``/funding/`` no
está cubierto.

Fechas: el extractor compartido no reconoce ordinales ingleses (``11th``), así
que el conector los normaliza a ``11 January 2027`` antes de llamar a
``extract_close_date`` con la etiqueta "Deadline:". Una tarjeta sin día de
cierre sale con ``close_date=None`` y la marca ``close-date-unknown``.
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

SOURCE_KEY = "research-ireland"
BASE_URL = "https://www.researchireland.ie/funding/"
ENTITY = "Research Ireland (Taighde Éireann)"
COUNTRY = "Ireland"
ALLOWED_DOMAINS = ("researchireland.ie", "www.researchireland.ie")
CATEGORIES = ["grants", "research", "ireland"]

# Ficha de programa/convocatoria: /funding/<slug>/. El listado queda fuera.
DETAIL_PATH_RE = re.compile(r"^/funding/[^/]+/$")

# Panel del listado que sí contiene convocatorias abiertas.
OPEN_PANEL_SELECTOR = "#tabpanel-open > div"

# "11th" / "23rd" / "1st" -> "11" / "23" / "1": el extractor compartido espera
# el día sin sufijo ordinal.
_ORDINAL_RE = re.compile(r"(\d{1,2})(?:st|nd|rd|th)\b")

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown -- la tarjeta no publica día de "
    "cierre; verificar en la ficha oficial]"
)

MAX_CANDIDATES = 60


def is_detail_url(url: str) -> bool:
    """True when *url* is a Research Ireland funding page under /funding/."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return bool(DETAIL_PATH_RE.match(parsed.path))


def normalize_ordinals(text: str) -> str:
    """Drop English ordinal suffixes so a shared extractor can read the date."""
    return _ORDINAL_RE.sub(r"\1", text)


def deadline_segment(text: str) -> str:
    """Return ``"Deadline: <date>"`` from the card text, or ``""``.

    El bloque "Deadline" del listado se recorta hasta el primer paréntesis o
    salto de sección para no arrastrar el resto de la tarjeta.
    """
    value = normalize_ordinals(clean_text(text))
    index = value.lower().find("deadline")
    if index < 0:
        return ""
    tail = value[index : index + 90]
    if "(" in tail:
        tail = tail[: tail.index("(")]
    return tail.strip()


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit unknown-close mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


def slug_of(url: str) -> str:
    return urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]


@register(SOURCE_KEY)
class ResearchIrelandConnector:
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
        """Offline, testable parse of the "Open" tabpanel."""
        tree = HTMLParser(html)
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, tuple[datetime | None, datetime | None]] = {}
        seen: set[str] = set()
        for card in tree.css(OPEN_PANEL_SELECTOR):
            title_node = card.css_first("h3")
            anchor = card.css_first('a[href*="/funding/"]')
            if title_node is None or anchor is None:
                continue
            href = (anchor.attributes.get("href") or "").strip()
            if not href:
                continue
            official_url = urljoin(page_url, href)
            if not is_detail_url(official_url) or official_url in seen:
                continue
            title = clean_text(title_node.text())
            if len(title) < 4:
                continue
            seen.add(official_url)
            segment = deadline_segment(card.text())
            close_date = extract_close_date(segment) if segment else None
            summary = clean_text(card.text())
            authoritative[official_url] = (None, close_date)
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=ENTITY,
                    country=COUNTRY,
                    official_url=official_url,
                    summary=summary[:700] or title,
                    categories=list(CATEGORIES),
                    topics=[SOURCE_KEY],
                    raw_text=summary[:2500] or title,
                    confidence_score=0.77,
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
            # its own deadline block: a card without one stays None (+ mark).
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
            return ValidationResult(ok=False, reason="URL is not a Research Ireland funding page")
        return ValidationResult(ok=True)
