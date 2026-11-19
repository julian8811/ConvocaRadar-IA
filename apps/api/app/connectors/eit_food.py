"""EIT Food — convocatorias abiertas (``open calls``).

Fuente: ``https://www.eitfood.eu/open-calls-overview`` (el listado que enlaza la
home; la home no lista convocatorias).

Medición en vivo (2026-11-18)
-----------------------------
* **Transporte**: HTML plano, 377.935 bytes (mucho ``srcset`` de imágenes),
  renderizado en el servidor. Sin navegador y sin API: una sola petición.
* **robots.txt**: ``200 text/plain`` (155 bytes): ``User-agent: *`` con
  ``Disallow`` de ``/cpresources/``, ``/vendor/``, ``/cache/``, ``/.env`` y
  ``/private/``. ``/open-calls-overview`` y ``/open-calls/<slug>`` permitidos.
* **Selectores medidos**: ``div.relative.flex.w-full.min-h-full.overflow-hidden``
  = **11** nodos y ``h3 a[href]`` = 12 (una tarjeta repite enlace por el botón
  "Continue reading"). Las 11 tarjetas son convocatorias: **0 de navegación**
  (el menú vive fuera de la tarjeta). Las 11 se reducen a **9 URLs distintas**
  porque el listado pinta dos tarjetas "Highlighted" que repiten (misma URL y
  mismo plazo) dos de las convocatorias.
* **Fechas**: 11/11 tarjetas declaran ``Deadline: <Month DD, YYYY>``
  (30 November 2026 … 27 January 2027). El sitio además publica archivo en
  ``/past-open-calls``, que **no** se parsea: el listado vigente ya trae el
  plazo. Las tarjetas que el sitio marca "Closed" traen cierre pasado y la
  política de vigencia las descarta.

Fechas autoritativas: sólo la etiqueta ``Deadline`` produce ``close_date`` y el
listado no publica apertura. Se restauran **después** de
``thin_fill_candidates``, que si no tomaría cualquier fecha de la descripción de
la tarjeta.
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
    extract_close_date_from_labels,
    fetch_httpx_text,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "eit-food"
BASE_URL = "https://www.eitfood.eu/open-calls-overview"
ENTITY = "EIT Food"
COUNTRY = "European Union"
REGION = "Europe"
ALLOWED_DOMAINS = ("www.eitfood.eu", "eitfood.eu")
CATEGORIES = ["innovation", "agrifood", "convocatorias", "european-union"]

#: Tarjeta de convocatoria del listado (medido: 11 nodos, 9 URLs únicas).
CARD_SELECTOR = "div.relative.flex.w-full.min-h-full.overflow-hidden"
#: Ficha de convocatoria: ``/open-calls/<slug>``.
DETAIL_PATH_RE = re.compile(r"^/open-calls/[a-z0-9-]+/?$")
CLOSE_DATE_LABELS = ("Deadline",)

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown — la tarjeta de EIT Food no publica "
    "'Deadline'; verificar el plazo en la ficha oficial]"
)

MAX_CANDIDATES = 60
REQUEST_TIMEOUT_SECONDS = 30


def is_detail_url(url: str) -> bool:
    """True cuando *url* es una ficha ``/open-calls/<slug>`` de EIT Food."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return bool(DETAIL_PATH_RE.match(parsed.path))


def canonical_url(url: str) -> str:
    """Quita query/fragment y normaliza la barra final."""
    parsed = urlparse(url)
    path = parsed.path.rstrip("/") + "/"
    return f"{parsed.scheme}://{parsed.netloc}{path}"


def slug_of(url: str) -> str:
    return urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]


def parse_deadline(text: str | None) -> datetime | None:
    """Fecha de la etiqueta ``Deadline`` de la tarjeta (sin inventar nada)."""
    if not text:
        return None
    return extract_close_date_from_labels(text, labels=CLOSE_DATE_LABELS)


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Marca explícita de cierre desconocido — nunca una fecha inventada."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"[:700]
    return candidate


def _card_title(card) -> str:
    anchor = card.css_first("h3 a[href]")
    if anchor is None:
        anchor = card.css_first("a[href]")
    return clean_text(anchor.text()) if anchor is not None else ""


def _card_link(card, page_url: str) -> str:
    for anchor in card.css("a[href]"):
        href = (anchor.attributes.get("href") or "").strip()
        if not href or href.startswith(("#", "mailto:", "javascript:")):
            continue
        link = urljoin(page_url, href)
        if is_detail_url(link):
            return link
    return ""


def _card_badge(card) -> str:
    for span in card.css("span"):
        text = clean_text(span.text())
        if (
            text
            and len(text) <= 20
            and text.lower()
            in {
                "open call",
                "closed",
                "highlighted",
                "coming soon",
            }
        ):
            return text
    return ""


@register(SOURCE_KEY)
class EitFoodOpenCallsConnector:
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
            timeout_seconds=REQUEST_TIMEOUT_SECONDS,
            retries=1,
        )
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=content,
            content_type=content_type,
        )

    def parse_html(self, html: str, page_url: str) -> list[OpportunityCandidate]:
        """Parse sincrónico y testeable del listado (sin red)."""
        tree = HTMLParser(html or "")
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, datetime | None] = {}
        seen: set[str] = set()
        for card in tree.css(CARD_SELECTOR):
            link = _card_link(card, page_url)
            if not link:
                continue
            title = _card_title(card)
            if len(title) < 5:
                continue
            official_url = canonical_url(link)
            if official_url in seen:
                # Tarjeta "Highlighted" que repite una convocatoria del grid.
                continue
            seen.add(official_url)

            card_text = clean_text(card.text())
            close_date = parse_deadline(card_text)
            authoritative[official_url] = close_date
            badge = _card_badge(card)

            candidate = OpportunityCandidate(
                title=title[:180],
                entity=ENTITY,
                country=COUNTRY,
                region=REGION,
                official_url=official_url,
                language="en",
                summary=card_text[:700] or title,
                categories=list(CATEGORIES),
                topics=[SOURCE_KEY, *([badge] if badge else [])],
                raw_text=card_text[:2500] or title,
                confidence_score=0.8,
                close_date=close_date,
                application_url=official_url,
                external_id=slug_of(official_url),
            )
            candidates.append(candidate)
            if len(candidates) >= MAX_CANDIDATES:
                break

        filled = thin_fill_candidates(candidates)
        restored: list[OpportunityCandidate] = []
        for candidate in filled:
            # `thin_fill` tomaría cualquier fecha de la descripción de la
            # tarjeta: sólo la etiqueta `Deadline` decide el cierre, y el
            # listado no publica apertura.
            candidate.close_date = authoritative.get(candidate.official_url)
            candidate.open_date = None
            restored.append(candidate if candidate.close_date else mark_close_unknown(candidate))
        return restored

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        if not raw.content:
            return []
        return self.parse_html(raw.content, raw.url or self.base_url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not an EIT Food open call")
        return ValidationResult(ok=True)
