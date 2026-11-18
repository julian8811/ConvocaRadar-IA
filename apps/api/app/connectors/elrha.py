"""Elrha — funding opportunities for humanitarian research and innovation (UK).

Fuente: ``https://www.elrha.org/funding-opportunities``. El listado es HTML
estático (Webflow CMS): una tarjeta ``div.funding-call-card`` por llamado con el
título en ``h3.funding-call-title``, el resumen en ``p`` /
``div.text-style-2lines`` y el ``a[href]`` hacia
``/funding-opportunities/<slug>``. **El listado no publica fechas**: el plazo y
el estado viven en la ficha, así que el conector pide la ficha de cada llamado.

Transporte (verificado en vivo, 2026-11-18): listado 200 ``text/html``,
84,0 KB, 6 tarjetas; fichas 200, 92-119 KB. ``robots.txt`` legible (200, 66
bytes): ``User-agent: *`` / ``Allow: /`` y el sitemap, sin ``Crawl-delay``. HTTP
plano alcanza: no hay WAF ni challenge. Presupuesto: 1 listado + hasta
``MAX_DETAIL_FETCHES`` fichas por corrida.

Estado del llamado, estructural (nunca por texto suelto):
- en el listado, la tarjeta cerrada lleva la clase extra ``old``
  (``class="funding-call-card old"``); la abierta es sólo
  ``funding-call-card``;
- en la ficha, el bloque ``div.closed-call-cta`` está **oculto** con la clase
  Webflow ``w-condition-invisible`` cuando el llamado sigue abierto, y se
  muestra sin ella cuando cerró.

Los llamados cerrados no producen candidato: un listado de convocatorias
cerradas no es una oportunidad. Medición: 1 abierto (EOI Humanitarian Health and
Climate Collaborative – Ethiopia, cierre 20 de noviembre de 2026) y 5 cerrados
(2022-2024).

Fechas: el único campo que alimenta ``close_date`` es el par etiquetado
``div.single-key-detail`` con etiqueta ``Application deadline`` (día, mes y año
en tres ``div.inline-text``). El plazo que el cuerpo del texto menciona
("deadline of 15:59 GMT on Monday 22nd January 2024") se documenta en el
resumen, nunca decide. Sin plazo publicado: ``close_date=None`` + marca
``close-date-unknown``. ``open_date`` no se publica en ningún campo etiquetado,
así que queda ``None``. La fecha autoritativa se restaura **después** de
``thin_fill_candidates``.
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
    fetch_httpx_text,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "elrha"
BASE_URL = "https://www.elrha.org/funding-opportunities"
ENTITY = "Elrha"
COUNTRY = "United Kingdom"
ALLOWED_DOMAINS = ("elrha.org", "www.elrha.org")
CATEGORIES = ["grants", "research", "humanitarian", "health", "innovation"]

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown -- la ficha no publica "
    "'Application deadline'; verificar en la convocatoria oficial]"
)

DETAIL_PATH_RE = re.compile(r"^/funding-opportunities/[a-z0-9-]+$", re.IGNORECASE)

# Fichas por corrida: el listado sirve 6 llamados; el tope deja margen para
# rondas nuevas sin convertir la corrida en un crawl.
MAX_DETAIL_FETCHES = 8
DETAIL_TIMEOUT_SECONDS = 30

# "20November2026": día, mes y año llegan en tres nodos contiguos.
_DEADLINE_RE = re.compile(r"(\d{1,2})\s*([A-Za-z]{3,9})\.?\s*(\d{4})")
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


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit unknown-close mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


def is_call_url(url: str) -> bool:
    """True when *url* is an Elrha funding-call detail page."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return bool(DETAIL_PATH_RE.match(parsed.path))


def parse_deadline(value: str | None) -> datetime | None:
    """Parse the ``Application deadline`` value (``20November2026``)."""
    match = _DEADLINE_RE.search(clean_text(value))
    if match is None:
        return None
    month = _MONTHS.get(match.group(2)[:3].lower())
    if month is None:
        return None
    try:
        return datetime(int(match.group(3)), month, int(match.group(1)))
    except ValueError:
        return None


def card_is_closed(card) -> bool:
    """True when the listing card carries the ``old`` class (closed call)."""
    classes = (card.attributes.get("class") or "").split()
    return "old" in classes


def detail_is_closed(html: str) -> bool:
    """True when the ficha shows the closed-call CTA.

    Webflow renders conditional-visibility elements hidden with
    ``w-condition-invisible``: the CTA carries it while the call is open.
    """
    tree = HTMLParser(html or "")
    for node in tree.css("div.closed-call-cta"):
        classes = (node.attributes.get("class") or "").split()
        if "w-condition-invisible" not in classes:
            return True
    return False


def key_details(html: str) -> dict[str, str]:
    """Return the ``div.single-key-detail`` label → value map of a ficha."""
    details: dict[str, str] = {}
    tree = HTMLParser(html or "")
    for block in tree.css("div.single-key-detail"):
        label_node = block.css_first("div.text-weight-semibold")
        if label_node is None:
            continue
        label = clean_text(label_node.text())
        if not label:
            continue
        value = clean_text(block.text())
        # El valor llega concatenado con la etiqueta al frente.
        if value.startswith(label):
            value = value[len(label) :]
        details.setdefault(label, clean_text(value))
    return details


def listing_cards(html: str, page_url: str) -> list[tuple[str, str, str]]:
    """Return (title, url, summary) for every open card of the listing."""
    tree = HTMLParser(html or "")
    cards: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for card in tree.css("div.funding-call-card"):
        if card_is_closed(card):
            continue
        title_node = card.css_first("h3.funding-call-title")
        anchor = card.css_first("a[href]")
        if title_node is None or anchor is None:
            continue
        href = (anchor.attributes.get("href") or "").strip()
        if not href:
            continue
        official_url = urljoin(page_url, href)
        if not is_call_url(official_url) or official_url in seen:
            continue
        title = clean_text(title_node.text())
        if len(title) < 5:
            continue
        seen.add(official_url)
        summary_node = card.css_first("p") or card.css_first("div.text-style-2lines")
        summary = clean_text(summary_node.text()) if summary_node is not None else ""
        cards.append((title, official_url, summary))
    return cards


@register(SOURCE_KEY)
class ElrhaFundingConnector:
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
            logger.warning("elrha_fetch_failed", url=self.base_url, error=str(exc))
            return RawSourceResult(
                source_key=self.source_key,
                url=self.base_url,
                content="",
                content_type="text/html",
                metadata={"fetch_error": str(exc)},
            )
        detail_pages: dict[str, str] = {}
        for _title, official_url, _summary in listing_cards(html, final_url)[:MAX_DETAIL_FETCHES]:
            try:
                _url, detail_html, _ct = await fetch_httpx_text(
                    official_url,
                    fallback_content_type="text/html",
                    timeout_seconds=DETAIL_TIMEOUT_SECONDS,
                    retries=1,
                    playwright_fallback=False,
                )
            except Exception as exc:  # one dead ficha never sinks the run
                logger.warning("elrha_detail_failed", url=official_url, error=str(exc))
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
        authoritative: dict[str, tuple[datetime | None, datetime | None]] = {}
        for title, official_url, summary in listing_cards(listing_html, page_url):
            detail_html = details.get(official_url) or ""
            if detail_html and detail_is_closed(detail_html):
                # El listado y la ficha discrepan → gana la ficha.
                continue
            fields = key_details(detail_html) if detail_html else {}
            close_date = parse_deadline(fields.get("Application deadline"))
            funding_raw = fields.get("Funding amount") or None
            authoritative[official_url] = (None, close_date)
            body = summary
            if detail_html:
                tree = HTMLParser(detail_html)
                for node in tree.css("script,style"):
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
                    confidence_score=0.8,
                    close_date=close_date,
                    funding_amount_raw=funding_raw,
                    external_id=urlparse(official_url).path.rsplit("/", 1)[-1],
                )
            )
        filled = thin_fill_candidates(candidates)
        restored: list[OpportunityCandidate] = []
        for candidate in filled:
            # `thin_fill` reads the body text, which repeats the deadline in
            # prose ("deadline of 15:59 GMT on Monday 22nd January 2024").
            # Only the labelled key detail decides.
            _open_date, close_date = authoritative.get(candidate.official_url, (None, None))
            candidate.open_date = None
            candidate.close_date = close_date
            restored.append(mark_close_unknown(candidate) if close_date is None else candidate)
        if not restored:
            logger.warning("elrha_no_open_calls", url=page_url)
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
            return ValidationResult(ok=False, reason="URL is not an Elrha funding-call page")
        return ValidationResult(ok=True)
