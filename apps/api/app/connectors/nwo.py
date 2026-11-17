"""NWO — Dutch Research Council, calls for proposals.

Fuente: ``https://www.nwo.nl/en/calls`` — listado HTML (Drupal + Search API) con
una tarjeta ``li.list-item > div.card`` por convocatoria: título y ficha en
``h3.card__title > a``, resumen en el ``<p>`` de ``div.card__info``, y el plazo en
``div.highlight li`` como ``<span class="card__subtitle">Upcoming submission
date</span><br> 5 December 2026 14:00 hrs.`` (también aparece como
``Closing date``). El listado se ordena por "Closing date (sooner-later)" por
defecto.

**Acceso intermitente (medido 2026-11-17).** La primera sonda dio **403** a
todo el host —home, ``/en/calls``, ``/rss``, ``/feed``, ``/sitemap.xml`` y el
propio ``robots.txt`` (403 con cuerpo HTML "Forbidden", 239 bytes)— con ``curl``
y con Chromium headless. Minutos después, el mismo día y desde la misma red,
``robots.txt`` (200, 2.317 bytes, plantilla Drupal) y ``/en/calls`` (200, 440.878
bytes, 12 tarjetas) respondieron bien: el 403 es intermitente, no un bloqueo
fijo. ``robots.txt`` no prohíbe ``/en/calls`` (sólo ``/core/``, ``/profiles/``,
``/admin/``, ``/search/``, ``/user/*``, ``/media/oembed``), así que el listado es
conforme y la fuente queda habilitada.

Fechas: en la página viva las tarjetas publican hoy Status/Budget y **ningún**
plazo (0/12 con fecha); el plazo, cuando existe, va en ``div.highlight`` con
``span.card__subtitle`` ("Upcoming submission date" / "Closing date") —visible en
el snapshot archivado y soportado por el parser—. Se descartan las tarjetas con
``div.status--closed``: una convocatoria cerrada no es una oportunidad. Sin
plazo, el candidato sale con ``close_date=None`` y la marca
``close-date-unknown``.

Fechas: el texto del plazo pasa a ``extract_close_date`` (las etiquetas
"submission date"/"closing date" y el formato ``5 December 2026 14:00 hrs.`` los
resuelve el extractor compartido, que tolera el sufijo de hora). Si la tarjeta no
publica plazo, el candidato sale con ``close_date=None`` y la marca
``close-date-unknown``.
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

SOURCE_KEY = "nwo-netherlands"
BASE_URL = "https://www.nwo.nl/en/calls"
ENTITY = "Dutch Research Council (NWO)"
COUNTRY = "Netherlands"
ALLOWED_DOMAINS = ("nwo.nl", "www.nwo.nl")
CATEGORIES = ["grants", "research", "netherlands"]

# Ficha de convocatoria: /en/calls/<slug>. El listado (/en/calls) y las páginas
# de línea de financiación (/en/funding/…) quedan fuera.
DETAIL_PATH_RE = re.compile(r"^/en/calls/[^/?#]+/?$")

# Etiquetas de plazo que publica la tarjeta.
_DEADLINE_LABELS = ("submission date", "closing date", "deadline")

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown — la convocatoria no publica plazo "
    "en el listado; verificar en la página oficial]"
)

MAX_CANDIDATES = 40


def is_detail_url(url: str) -> bool:
    """True when *url* is an NWO call page under /en/calls/."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return bool(DETAIL_PATH_RE.match(parsed.path))


def deadline_text(card) -> str:
    """Return the deadline cell text of a call card (``""`` when absent)."""
    for item in card.css("div.highlight li"):
        label_node = item.css_first("span.card__subtitle")
        if label_node is None:
            continue
        label = clean_text(label_node.text()).lower()
        if not any(token in label for token in _DEADLINE_LABELS):
            continue
        value = clean_text(item.text()).replace(clean_text(label_node.text()), "", 1).strip()
        if value:
            return value
    return ""


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit unknown-close mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


def slug_of(url: str) -> str:
    return urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]


@register(SOURCE_KEY)
class NwoNetherlandsConnector:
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
        )
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=content,
            content_type=content_type,
        )

    def parse_html(self, html: str, page_url: str) -> list[OpportunityCandidate]:
        """Offline, testable parse of the calls listing."""
        tree = HTMLParser(html)
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, tuple[datetime | None, datetime | None]] = {}
        seen: set[str] = set()
        for card in tree.css("li.list-item, div.card"):
            anchor = card.css_first("h3.card__title a[href]")
            if anchor is None:
                continue
            href = (anchor.attributes.get("href") or "").strip()
            if not href:
                continue
            official_url = urljoin(page_url, href)
            if not is_detail_url(official_url) or official_url in seen:
                continue
            title = clean_text(anchor.text())
            if len(title) < 6:
                continue
            seen.add(official_url)
            summary_node = card.css_first("div.card__info p")
            summary = clean_text(summary_node.text()) if summary_node is not None else ""
            if card.css_first("div.status--closed") is not None:
                continue  # convocatoria cerrada: no es una oportunidad
            deadline = deadline_text(card)
            close_date = extract_close_date(deadline) if deadline else None
            authoritative[official_url] = (None, close_date)
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=ENTITY,
                    country=COUNTRY,
                    official_url=official_url,
                    summary=(summary or deadline or title)[:700],
                    categories=list(CATEGORIES),
                    topics=[SOURCE_KEY],
                    raw_text=clean_text(card.text())[:2500] or title,
                    confidence_score=0.74,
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
            # its own date cell: a cell without a date stays None (+ mark).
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
            return ValidationResult(ok=False, reason="URL is not an NWO call page")
        return ValidationResult(ok=True)
