"""Royal Society — subvenciones y fellowships (pestaña de convocatorias abiertas).

Fuente: ``https://royalsociety.org/grants/search/grant-listings/``. El listado es
una rejilla de tarjetas ``article.card--grant``: título en ``h4.card__title``,
ficha en ``a.card__link`` (``/grants/<slug>/``), estado en ``span.card__tag``
(``Open`` / ``Closed``) y plazo en ``div.card__meta strong`` con la forma
``Closing 03 December 2026``.

Transporte (medido en vivo, 2026-11-18). El listado plateado **pagina por JS**:
12 tarjetas visibles de 30, con un botón *Load more* (``data-load-more="true"``,
sin ``href``) que pide la página siguiente por XHR; ``?page=2`` y variantes
devuelven las mismas 12 tarjetas. La interfaz pide la pestaña ``open`` al mismo
controlador que sirve el listado::

    POST /api/sitecore/GrantListings/PostGrantListings
    {"tab": "open", "page": 1}

respuesta 200 ``text/html`` de 3.827 bytes, 2 tarjetas y el contador "You've
viewed 2 of 2" — es decir, el conjunto completo de convocatorias abiertas. Se
usa ese endpoint (el mismo que usa el sitio) y, si falla, se cae al listado
público: 12 tarjetas, 1 abierta y fechada (la otra abierta, Partnership Grants,
sólo aparece en la primera página del filtro sin recorrer).

``robots.txt`` legible (200, ``text/plain``, 205 bytes): ``Allow: /`` con
``Disallow`` de dos rutas de búsqueda (``/search#?query=``,
``/Blog/tagsearchresult/?``) y los sitemaps. Sin ``Crawl-delay``. El listado, el
endpoint de la pestaña y las fichas ``/grants/<slug>/`` no están prohibidos.

Fechas: **sólo** la etiqueta ``Closing <fecha>`` produce ``close_date``. La
tarjeta de Newton International Fellowships publica ``Opening 13 January 2027``
y las cerradas no publican nada; ``Open``/``Opening`` nunca se convierten en
cierre ni en apertura, así que ``open_date`` queda siempre en ``None``. La fecha
autoritativa se restaura **después** de ``thin_fill_candidates``, que si no
tomaría cualquier fecha del texto de la tarjeta. Una tarjeta abierta sin
etiqueta ``Closing`` sale con ``close_date=None`` y la marca
``close-date-unknown`` — nunca con una fecha inventada.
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
    BROWSER_UA,
    clean_text,
    extract_close_date_from_labels,
    fetch_httpx_text,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "royal-society"
BASE_URL = "https://royalsociety.org/grants/search/grant-listings/"
#: Endpoint que consume la propia pestaña "Open" del listado.
API_URL = "https://royalsociety.org/api/sitecore/GrantListings/PostGrantListings"
ENTITY = "Royal Society"
COUNTRY = "United Kingdom"
ALLOWED_DOMAINS = ("royalsociety.org", "www.royalsociety.org")
CATEGORIES = ["grants", "research", "science", "united kingdom"]

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown -- la tarjeta de la Royal Society "
    "publica sólo la apertura o ningún plazo; verificar la fecha de cierre en la "
    "ficha oficial]"
)

REQUEST_HEADERS = {
    "User-Agent": BROWSER_UA,
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "en-GB,en;q=0.9",
}

#: La única etiqueta que declara cierre en la tarjeta.
CLOSING_LABELS = ("Closing",)

MAX_CANDIDATES = 30

#: Ficha de convocatoria: un solo segmento bajo /grants/.
DETAIL_PATH_RE = re.compile(r"^/grants/([a-z0-9-]+)/?$", re.IGNORECASE)
#: Páginas informativas que comparten la forma `/grants/<slug>/` sin ser fichas.
NON_CALL_SLUGS = frozenset(
    {
        "applications",
        "application-dates",
        "about-grants",
        "contact-details-grants-programmes",
        "global-talent-visa-overview",
        "training-networking-opportunities",
    }
)


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit unknown-close mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


def parse_closing_label(text: str | None) -> datetime | None:
    """Fecha de la etiqueta ``Closing``; ``Opening`` y ``Closed`` no cuentan.

    Exige día, mes y año: ``April 2027`` no produce fecha.
    """
    if not text:
        return None
    return extract_close_date_from_labels(text, labels=CLOSING_LABELS)


def is_grant_url(url: str) -> bool:
    """True cuando *url* es una ficha ``/grants/<slug>/`` del propio host."""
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


def _card_link(card: LexborNode, page_url: str) -> tuple[str, str]:
    anchor = card.css_first("a.card__link") or card.css_first("a[href]")
    if anchor is None:
        return "", ""
    href = (anchor.attributes.get("href") or "").strip()
    if not href:
        return "", ""
    return urljoin(page_url, href), href


def _card_title(card: LexborNode) -> str:
    for selector in ("h4.card__title", "h5.card__title", "h3.card__title", "h4", "h3"):
        node = card.css_first(selector)
        if node is not None:
            title = clean_text(node.text())
            if title:
                return title
    return ""


def _card_status(card: LexborNode) -> str:
    node = card.css_first("span.card__tag")
    return clean_text(node.text()).strip().lower() if node is not None else ""


def _card_meta(card: LexborNode) -> str:
    node = card.css_first("div.card__meta")
    return clean_text(node.text()) if node is not None else ""


def _card_description(card: LexborNode) -> str:
    node = card.css_first("div.card__desc") or card.css_first("p")
    return clean_text(node.text()) if node is not None else ""


@register(SOURCE_KEY)
class RoyalSocietyConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        # La pestaña "open" del propio listado es el listado completo; el HTML
        # paginado sólo muestra una de las dos convocatorias abiertas.
        try:
            final_url, html, content_type = await fetch_httpx_text(
                API_URL,
                headers=REQUEST_HEADERS,
                method="POST",
                payload={"tab": "open", "page": 1},
                fallback_content_type="text/html",
                timeout_seconds=45,
                retries=1,
                playwright_fallback=False,
            )
            return RawSourceResult(
                source_key=self.source_key,
                url=final_url or BASE_URL,
                content=html,
                content_type=content_type,
            )
        except Exception as exc:
            logger.warning("royal_society_open_tab_failed", url=API_URL, error=str(exc))
        try:
            final_url, html, content_type = await fetch_httpx_text(
                self.base_url,
                headers=REQUEST_HEADERS,
                fallback_content_type="text/html",
                timeout_seconds=45,
                retries=1,
                playwright_fallback=False,
            )
        except Exception as exc:
            logger.warning("royal_society_fetch_failed", url=self.base_url, error=str(exc))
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
        """Offline, testable parse of the open-grants cards."""
        tree = HTMLParser(html)
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, datetime | None] = {}
        seen: set[str] = set()
        for card in tree.css("article.card--grant"):
            official_url, _ = _card_link(card, page_url)
            if not official_url or official_url in seen:
                continue
            if _card_status(card) != "open":
                # `Closed` no es una convocatoria abierta y no publica plazo.
                continue
            title = _card_title(card)
            if len(title) < 5:
                continue
            if not is_grant_url(official_url):
                # Ficha de otro host o ruta informativa: no se emite.
                continue
            seen.add(official_url)
            meta = _card_meta(card)
            close_date = parse_closing_label(meta)
            authoritative[official_url] = close_date
            description = _card_description(card)
            summary = f"{title}. {meta}".strip() if meta else (description or title)
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=ENTITY,
                    country=COUNTRY,
                    official_url=official_url,
                    language="en",
                    summary=summary[:700],
                    categories=list(CATEGORIES),
                    topics=[SOURCE_KEY],
                    raw_text=f"{title}. {description}. {meta}"[:2500],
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
            # `thin_fill` lee cualquier fecha de la tarjeta: `Opening 13 January
            # 2027` se colaría como cierre y como apertura. Sólo la etiqueta
            # `Closing` decide el cierre, y la tarjeta no publica apertura.
            candidate.open_date = None
            candidate.close_date = close_date
            restored.append(mark_close_unknown(candidate) if close_date is None else candidate)
        if not restored:
            logger.warning("royal_society_no_candidates", url=page_url)
        return restored

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        if not raw.content:
            return []
        return self.parse_html(raw.content, raw.url or self.base_url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_grant_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not a Royal Society grant sheet")
        return ValidationResult(ok=True)
