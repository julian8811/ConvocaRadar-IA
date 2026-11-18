"""Science for Africa Foundation — tenders and RFPs (procurement calls).

Fuente: ``https://scienceforafrica.foundation/tenders``. El sitio Drupal
publica la vista ``tenders-block-1-2`` con un bloque por convocatoria: título en
``a.clickable-title > h5``, plazo en ``p > span.text-bold`` ("Deadline: ")
seguido de un ``<time datetime="…">`` con la fecha en ISO-8601, y el cuerpo
introductorio en el ``div`` siguiente. El enlace de detalle es
``/tender/<slug>`` — **con un espacio final** en el ``href`` tal como lo sirve
el sitio, así que se normaliza antes de usarlo.

Medición en vivo (2026-11-18): HTTP plano, 200 ``text/html``, 52.681 bytes,
**1 candidato** y **1 con ``close_date``** (RFP for consultancy services for
Strategy Development Support, deadline 2026-12-18). Una sola petición por
corrida.

``robots.txt`` legible (200, ``text/plain``, 2.027 bytes, Drupal por defecto):
prohíbe ``/core/``, ``/profiles/``, ``/admin/``, ``/search/``, ``/user/*``,
``/node/add/`` y ``/filter/tips``; el listado ``/tenders`` y las fichas
``/tender/<slug>`` no están prohibidos.

La página hermana ``/funding`` publica becas y financiación de investigación y
declara literalmente "Currently we have no opportunities available, check
periodically for updates", así que no es la fuente de este conector: los
llamados fechados viven en ``/tenders``.

Fechas: el ``datetime`` del ``<time>`` (o, si falta, la frase etiquetada
"Deadline: <fecha>") decide el ``close_date``. Cualquier otra fecha del bloque
—la del cuerpo introductorio, la de publicación— no es el cierre. La página no
publica apertura: ``open_date`` queda siempre en ``None``. Sin plazo parseable
el candidato sale con ``close_date=None`` y la marca ``close-date-unknown``. La
fecha autoritativa se restaura **después** de ``thin_fill_candidates``, que si
no tomaría la primera fecha que encuentre en el texto del bloque.

``official_url`` es la ficha en ``scienceforafrica.foundation``. El pliego PDF
se descarga del mismo host; sus enlaces no son la ficha.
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

SOURCE_KEY = "science-for-africa"
BASE_URL = "https://scienceforafrica.foundation/tenders"
ENTITY = "Science for Africa Foundation"
COUNTRY = "Kenya"
ALLOWED_DOMAINS = ("scienceforafrica.foundation", "www.scienceforafrica.foundation")
CATEGORIES = ["grants", "research", "health", "tenders", "africa"]

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown -- el bloque de este tender no "
    "publica plazo; verificar en la ficha oficial]"
)

# Ficha del tender: ``/tender/<slug>`` (un solo segmento).
DETAIL_PATH_RE = re.compile(r"^/tender/[a-z0-9-]+/?$", re.IGNORECASE)

MAX_CANDIDATES = 10

# Sólo la etiqueta de plazo cuenta cuando falta el <time>.
_DEADLINE_RE = re.compile(
    r"\b(?:Deadline|Closing\s+date|Submission\s+deadline)\b\s*[:\-\u2013]?\s*"
    # El dia de la semana delante de la fecha ("Deadline: Friday, December 18, 2026").
    r"(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)[A-Za-z]*\.?,?\s+)?"
    r"(\d{1,2}(?:st|nd|rd|th)?\s+[A-Za-z]{3,9},?\s+\d{4}"
    r"|[A-Za-z]{3,9}\.?\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{4}"
    r"|\d{1,2}[/-]\d{1,2}[/-]\d{4}"
    r"|\d{4}-\d{2}-\d{2})",
    re.IGNORECASE,
)


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit unknown-close mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


def is_detail_url(url: str) -> bool:
    """True when *url* is a Science for Africa Foundation ``/tender/<slug>`` page."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return bool(DETAIL_PATH_RE.match(parsed.path))


def parse_iso_datetime(value: str | None) -> datetime | None:
    """Parse the ``datetime`` attribute of the deadline ``<time>`` element."""
    text = (value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return datetime(parsed.year, parsed.month, parsed.day)


def parse_deadline(value: str | None) -> datetime | None:
    """Parse a ``Deadline: <fecha>`` phrase; any other date yields nothing."""
    text = clean_text(value)
    if not text:
        return None
    match = _DEADLINE_RE.search(text)
    if match is None:
        return None
    return parse_date_text(match.group(1))


def _tender_blocks(tree: HTMLParser) -> list[LexborNode]:
    """Blocks of the ``tenders`` view: one per published tender."""
    blocks: list[LexborNode] = []
    for node in tree.css("div.col-md-12"):
        if node.css_first("a.clickable-title") is not None:
            blocks.append(node)
    if blocks:
        return blocks
    # Fallback: sin el wrapper de la vista, cada ficha cuelga de su ancla.
    return [anchor for anchor in tree.css("a.clickable-title")]


def _block_body(block: LexborNode, deadline_node: LexborNode | None) -> str:
    """Visible text of the block, without the ``Deadline`` line."""
    deadline_text = clean_text(deadline_node.text()) if deadline_node is not None else ""
    parts: list[str] = []
    for node in block.css("h5, p"):
        value = clean_text(node.text())
        if not value or (deadline_node is not None and deadline_text and value == deadline_text):
            continue
        parts.append(value)
    return " · ".join(parts)


@register(SOURCE_KEY)
class ScienceForAfricaTendersConnector:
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
            logger.warning("science_for_africa_fetch_failed", url=self.base_url, error=str(exc))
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
        """Offline, testable parse of the ``tenders`` view."""
        tree = HTMLParser(html)
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, datetime | None] = {}
        seen: set[str] = set()
        for block in _tender_blocks(tree):
            anchor = (
                (block if block.tag == "a" else None)
                or block.css_first("a.clickable-title")
                or block.css_first("a[href]")
            )
            if anchor is None:
                continue
            # El `href` real trae un espacio final ("...-foundation ").
            href = (anchor.attributes.get("href") or "").strip()
            if not href:
                continue
            official_url = urljoin(page_url, href).strip()
            if not is_detail_url(official_url) or official_url in seen:
                continue
            heading = block.css_first("h5") or anchor.css_first("h5")
            title = clean_text(heading.text() if heading is not None else anchor.text())
            if len(title) < 8:
                continue
            seen.add(official_url)
            time_node = block.css_first("time[datetime]")
            close_date = None
            if time_node is not None:
                close_date = parse_iso_datetime(time_node.attributes.get("datetime"))
                if close_date is None:
                    close_date = parse_date_text(clean_text(time_node.text()))
            if close_date is None:
                close_date = parse_deadline(block.text())
            authoritative[official_url] = close_date
            body = _block_body(block, time_node)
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
                    external_id=urlparse(official_url).path.rstrip("/").rsplit("/", 1)[-1],
                )
            )
            if len(candidates) >= MAX_CANDIDATES:
                break
        filled = thin_fill_candidates(candidates)
        restored: list[OpportunityCandidate] = []
        for candidate in filled:
            close_date = authoritative.get(candidate.official_url)
            # `thin_fill` tomaría cualquier fecha del bloque. Sólo el <time> del
            # plazo (o la frase "Deadline:") decide el cierre, y la página no
            # publica apertura.
            candidate.open_date = None
            candidate.close_date = close_date
            restored.append(mark_close_unknown(candidate) if close_date is None else candidate)
        if not restored:
            logger.warning("science_for_africa_no_candidates", url=page_url)
        return restored

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_html(raw.content, raw.url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(
                ok=False, reason="URL is not a Science for Africa Foundation tender sheet"
            )
        return ValidationResult(ok=True)
