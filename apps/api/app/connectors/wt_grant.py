"""William T. Grant Foundation — oportunidades de financiación.

Fuente: ``https://wtgrantfoundation.org/funding``. El listado publica seis
tarjetas ``div.post-preview`` y cada una lleva su propia tabla de estado::

    <div class="lib-card--funding-table">
      <div class="lib-card--funding-table-row">
        <div class="lib-card--funding-table-cell">Status:</div>
        <div class="lib-card--funding-table-cell">Open</div>
      </div>
      ... Open date: November 11, 2026
      ... Next Deadline: January 6, 2027 3:00 pm EST

Medición en vivo (2026-11-18): HTTP plano, 200 ``text/html``, 37.279 bytes, **6
tarjetas: 2 con ``Status: Open`` y ``Next Deadline: January 6, 2027 3:00 pm
EST``** (Research Grants on Reducing Inequality y Research Grants on Improving
the Use of Research Evidence) y 4 con ``Status: Closed`` y sin plazo. El listado
trae las fichas enlazadas en ``a.abs-full`` (``/funding/<slug>``) y el título en
``h2.lib-card--title``.

``robots.txt`` legible (200, ``text/plain``, 195 bytes, bloque Yoast):
``Disallow:`` vacío y sitemap, pero **``Crawl-delay: 10``** — por eso el conector
hace exactamente **una petición** y no recorre las fichas: la tabla de estado ya
viene en el listado, y pedir seis fichas más violaría el crawl-delay.

Transporte real: **httpx recibe 403 de Cloudflare** aunque ``curl`` lea la misma
URL con el mismo UA (fingerprint TLS del cliente). El ``fetch`` pide el render de
Playwright, que devuelve 160.563 bytes y produce los mismos 2 candidatos: render
opt-in, sólo donde el HTML plano no alcanza (S2).

Fechas: sólo la fila ``Next Deadline:`` produce ``close_date``. ``Open date:
November 11, 2026`` es la **apertura** y se descarta como cierre y como apertura
(``open_date`` queda en ``None``). La fecha autoritativa se restaura **después**
de ``thin_fill_candidates``, que si no tomaría la apertura —o la fecha de una
noticia del listado— como cierre. Una tarjeta ``Open`` sin ``Next Deadline`` sale
con ``close_date=None`` + ``close-date-unknown``.
"""

from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import urlparse

import structlog
from selectolax.lexbor import LexborHTMLParser as HTMLParser
from selectolax.lexbor import LexborNode

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import (
    BROWSER_UA,
    clean_text,
    extract_close_date_from_labels,
    fetch_httpx_text,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "wt-grant-foundation"
BASE_URL = "https://wtgrantfoundation.org/funding"
ENTITY = "William T. Grant Foundation"
COUNTRY = "United States"
ALLOWED_DOMAINS = ("wtgrantfoundation.org", "www.wtgrantfoundation.org")
CATEGORIES = ["grants", "research", "youth", "education", "united states"]

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown -- la tabla de estado del W. T. Grant "
    "Foundation no publica próximo plazo para esta convocatoria; verificar en la "
    "ficha oficial]"
)

#: La única fila que declara cierre.
DEADLINE_LABEL = "Next Deadline:"
#: Fila de apertura: se lee para el registro, nunca como cierre.
OPEN_DATE_LABEL = "Open date:"
STATUS_LABEL = "Status:"

MAX_CANDIDATES = 20

REQUEST_HEADERS = {
    "User-Agent": BROWSER_UA,
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "en-US,en;q=0.9",
}

#: Ficha de programa: un solo segmento bajo /funding/.
DETAIL_PATH_RE = re.compile(r"^/funding/([a-z0-9-]+)/?$", re.IGNORECASE)
#: Páginas con la misma forma que no son convocatorias.
NON_CALL_SLUGS = frozenset({"grantee-forms"})


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit unknown-close mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


def parse_next_deadline(value: str | None) -> datetime | None:
    """Fecha de la fila ``Next Deadline:`` (exige día, mes y año)."""
    if not value:
        return None
    return extract_close_date_from_labels(
        f"{DEADLINE_LABEL} {value}", labels=(DEADLINE_LABEL.rstrip(":"),)
    )


def is_program_url(url: str) -> bool:
    """True cuando *url* es una ficha ``/funding/<slug>`` del propio host."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    match = DETAIL_PATH_RE.match(parsed.path)
    if match is None:
        return False
    return match.group(1).lower() not in NON_CALL_SLUGS


def slug_of(url: str) -> str:
    match = DETAIL_PATH_RE.match(urlparse(url).path)
    return match.group(1).lower() if match else ""


def funding_rows(card: LexborNode) -> dict[str, str]:
    """``{etiqueta: valor}`` de la tabla ``Status / Open date / Next Deadline``."""
    rows: dict[str, str] = {}
    for row in card.css("div.lib-card--funding-table-row"):
        cells = [clean_text(cell.text()) for cell in row.css("div.lib-card--funding-table-cell")]
        if len(cells) >= 2 and cells[0]:
            rows[cells[0]] = cells[1]
    return rows


def _card_title(card: LexborNode) -> str:
    node = card.css_first("h2.lib-card--title") or card.css_first("h2")
    return clean_text(node.text()) if node is not None else ""


def _card_link(card: LexborNode) -> str:
    anchor = card.css_first("a.abs-full") or card.css_first("a[href*='/funding/']")
    if anchor is None:
        return ""
    return (anchor.attributes.get("href") or "").strip()


def is_open_card(rows: dict[str, str]) -> bool:
    return rows.get(STATUS_LABEL, "").strip().lower() == "open"


@register(SOURCE_KEY)
class WtGrantFoundationConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        # robots.txt pide Crawl-delay: 10 → una sola petición: el listado ya trae
        # la tabla de estado de cada programa.
        try:
            final_url, html, content_type = await fetch_httpx_text(
                self.base_url,
                headers=REQUEST_HEADERS,
                fallback_content_type="text/html",
                timeout_seconds=90,
                retries=1,
                # httpx recibe 403 de Cloudflare (fingerprint TLS); el render
                # de Playwright sí sirve el listado. Sigue siendo una petición.
                playwright_fallback=True,
            )
        except Exception as exc:
            logger.warning("wt_grant_fetch_failed", url=self.base_url, error=str(exc))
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
        """Offline, testable parse of the program cards and their status table."""
        tree = HTMLParser(html)
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, datetime | None] = {}
        seen: set[str] = set()
        for card in tree.css("div.post-preview"):
            official_url = _card_link(card)
            if not official_url or official_url in seen or not is_program_url(official_url):
                continue
            rows = funding_rows(card)
            if not is_open_card(rows):
                continue
            title = _card_title(card)
            if len(title) < 5:
                continue
            seen.add(official_url)
            deadline_value = rows.get(DEADLINE_LABEL, "")
            close_date = parse_next_deadline(deadline_value)
            authoritative[official_url] = close_date
            body = clean_text(card.text())
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=ENTITY,
                    country=COUNTRY,
                    official_url=official_url,
                    language="en",
                    summary=(
                        f"{title}. Next deadline: {deadline_value}." if deadline_value else title
                    )[:700],
                    categories=list(CATEGORIES),
                    topics=[SOURCE_KEY],
                    raw_text=f"{title}. {body}"[:2500],
                    confidence_score=0.8,
                    close_date=close_date,
                    external_id=slug_of(official_url),
                )
            )
            if len(candidates) >= MAX_CANDIDATES:
                break
        filled = thin_fill_candidates(candidates)
        restored: list[OpportunityCandidate] = []
        for candidate in filled:
            close_date = authoritative.get(candidate.official_url)
            # `thin_fill` tomaría `Open date: November 11, 2026` como cierre y
            # como apertura. Sólo la fila `Next Deadline:` decide el cierre y la
            # apertura no se propaga: queda en None.
            candidate.open_date = None
            candidate.close_date = close_date
            restored.append(mark_close_unknown(candidate) if close_date is None else candidate)
        if not restored:
            logger.warning("wt_grant_no_candidates", url=page_url)
        return restored

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        if not raw.content:
            return []
        return self.parse_html(raw.content, raw.url or self.base_url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_program_url(candidate.official_url):
            return ValidationResult(
                ok=False, reason="URL is not a William T. Grant Foundation program sheet"
            )
        return ValidationResult(ok=True)
