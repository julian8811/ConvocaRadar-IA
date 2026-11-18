"""Jacobs Foundation — convocatorias abiertas de sus programas.

Fuente: ``https://jacobsfoundation.org``. Los listados del sitio
(``/program-landing/``, 22 fichas de actividad; ``/global-projects/``,
``/our-activities/``) **no publican estado ni plazo**: sólo títulos y enlaces. El
plazo vive en la prosa de cada ficha de actividad, junto a un estado
``div.programme_status`` (``Open`` / ``Closed``) cuando el sitio lo pinta.

Descubrimiento (medido en vivo, 2026-11-18). Recorrer las 22 fichas para saber
cuáles están abiertas serían 22 peticiones sin garantía; el sitio es WordPress y
su **API REST documentada** busca en el contenido::

    GET /wp-json/wp/v2/activity?search=Applications%20close
        &per_page=20&_fields=id,link,title

devuelve 2 fichas (``the-klaus-j-jacobs-research-prize`` y
``the-klaus-j-jacobs-best-practice-prizes``). Se piden como máximo
``MAX_ACTIVITY_PAGES`` fichas, y la que declara ``programme_status`` "Closed" se
descarta. Resultado: **1 candidato** —Klaus J. Jacobs Research Prize, "Applications
close 31 January 2027"— y 1 descartado por estado.

``robots.txt`` legible (200, ``text/plain``, 178 bytes, bloque Yoast):
``Disallow:`` vacío, sitemap, sin ``Crawl-delay``. La API REST y las fichas
``/activity/<slug>/`` no están prohibidas.

Fechas: sólo la etiqueta ``Applications close`` produce ``close_date`` y exige
día, mes y año. La ficha del CIFAR Research Fellowship publica ``The 2027 call
for applications opens on 25 November`` — apertura sin año de cierre, y en todo
caso apertura: no se convierte en cierre. ``open_date`` queda en ``None`` en
todos los casos y la fecha autoritativa se restaura **después** de
``thin_fill_candidates``, que si no tomaría cualquier fecha de la prosa
(``published on …``, ``Fellows meet in March 2027``). Sin etiqueta: ``None`` +
marca ``close-date-unknown``.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from urllib.parse import urlparse

import structlog
from selectolax.lexbor import LexborHTMLParser as HTMLParser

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

SOURCE_KEY = "jacobs-foundation"
BASE_URL = "https://jacobsfoundation.org/program-landing/"
#: Búsqueda REST de WordPress sobre el contenido de las fichas de actividad.
SEARCH_URL = (
    "https://jacobsfoundation.org/wp-json/wp/v2/activity"
    "?search=Applications%20close&per_page=20&_fields=id,link,title"
)
ENTITY = "Jacobs Foundation"
COUNTRY = "Switzerland"
ALLOWED_DOMAINS = ("jacobsfoundation.org", "www.jacobsfoundation.org")
CATEGORIES = ["grants", "research", "education", "fellowships", "switzerland"]

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown -- la ficha de actividad de la Jacobs "
    "Foundation no publica la fecha de cierre; verificar el plazo en la ficha oficial]"
)

CLOSING_LABELS = ("Applications close",)
CLOSED_STATUS = "closed"
MAX_ACTIVITY_PAGES = 5
MAX_CANDIDATES = 10

REQUEST_HEADERS = {
    "User-Agent": BROWSER_UA,
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "en-GB,en;q=0.9",
}

#: Ficha de actividad: /activity/<slug>/ (el listado /activity/ no es ficha).
ACTIVITY_PATH_RE = re.compile(r"^/activity/([a-z0-9-]+)/?$", re.IGNORECASE)


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit unknown-close mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


def parse_applications_close(text: str | None) -> datetime | None:
    """Fecha de la etiqueta ``Applications close`` (día, mes y año)."""
    if not text:
        return None
    return extract_close_date_from_labels(text, labels=CLOSING_LABELS)


def is_activity_url(url: str) -> bool:
    """True cuando *url* es una ficha ``/activity/<slug>/`` del propio host."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return bool(ACTIVITY_PATH_RE.match(parsed.path))


def slug_of(url: str) -> str:
    match = ACTIVITY_PATH_RE.match(urlparse(url).path)
    return match.group(1).lower() if match else ""


def activity_links(payload_text: str) -> list[str]:
    """Enlaces de actividad del payload REST, filtrados al propio host."""
    try:
        payload = json.loads(payload_text)
    except (json.JSONDecodeError, TypeError):
        return []
    if not isinstance(payload, list):
        return []
    links: list[str] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        link = clean_text(str(item.get("link") or "")).strip()
        if link and is_activity_url(link) and link not in links:
            links.append(link)
    return links


def programme_status(html: str) -> str:
    """Estado declarado por la ficha (``Open`` / ``Closed``); '' si no lo pinta."""
    tree = HTMLParser(html)
    node = tree.css_first("div.programme_status")
    const = clean_text(node.text()).strip().lower() if node is not None else ""
    return const


def page_title(html: str) -> str:
    tree = HTMLParser(html)
    node = tree.css_first("h1.section_title") or tree.css_first("h1")
    return clean_text(node.text()) if node is not None else ""


def page_text(html: str) -> str:
    tree = HTMLParser(html)
    body = tree.body
    return clean_text(body.text()) if body is not None else clean_text(html)


@register(SOURCE_KEY)
class JacobsFoundationConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        try:
            _, payload, _ = await fetch_httpx_text(
                SEARCH_URL,
                headers=REQUEST_HEADERS,
                fallback_content_type="application/json",
                timeout_seconds=45,
                retries=1,
                playwright_fallback=False,
            )
        except Exception as exc:
            logger.warning("jacobs_search_failed", url=SEARCH_URL, error=str(exc))
            return RawSourceResult(
                source_key=self.source_key,
                url=self.base_url,
                content="",
                content_type="application/json",
                metadata={"fetch_error": str(exc), "detail_pages": {}},
            )
        links = activity_links(payload)
        pages: dict[str, str] = {}
        for url in links[:MAX_ACTIVITY_PAGES]:
            try:
                _, html, _ = await fetch_httpx_text(
                    url,
                    headers=REQUEST_HEADERS,
                    fallback_content_type="text/html",
                    timeout_seconds=30,
                    retries=1,
                    playwright_fallback=False,
                )
            except Exception as exc:  # una ficha caída no hunde la corrida
                logger.warning("jacobs_activity_failed", url=url, error=str(exc))
                continue
            pages[url] = html
        return RawSourceResult(
            source_key=self.source_key,
            url=self.base_url,
            content=payload,
            content_type="application/json",
            metadata={"detail_pages": pages},
        )

    def parse_pages(self, pages: dict[str, str]) -> list[OpportunityCandidate]:
        """Offline, testable parse of the activity sheets reached from the search."""
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, datetime | None] = {}
        for url, html in pages.items():
            if not is_activity_url(url):
                continue
            if CLOSED_STATUS in programme_status(html):
                # La ficha declara el estado; no hay plazo que buscar.
                continue
            title = page_title(html)
            if len(title) < 5:
                continue
            text = page_text(html)
            close_date = parse_applications_close(text)
            authoritative[url] = close_date
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=ENTITY,
                    country=COUNTRY,
                    official_url=url,
                    language="en",
                    summary=title,
                    categories=list(CATEGORIES),
                    topics=[SOURCE_KEY],
                    raw_text=text[:2500] or title,
                    confidence_score=0.78,
                    close_date=close_date,
                    external_id=slug_of(url),
                )
            )
            if len(candidates) >= MAX_CANDIDATES:
                break
        filled = thin_fill_candidates(candidates)
        restored: list[OpportunityCandidate] = []
        for candidate in filled:
            close_date = authoritative.get(candidate.official_url)
            # `thin_fill` tomaría cualquier fecha de la prosa de la ficha
            # (`published on …`, `opens on 25 November`, hitos del programa).
            # Sólo `Applications close` decide el cierre, y la ficha no publica
            # apertura como para propagarla.
            candidate.open_date = None
            candidate.close_date = close_date
            restored.append(mark_close_unknown(candidate) if close_date is None else candidate)
        return restored

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        pages = raw.metadata.get("detail_pages") if raw.metadata else None
        if isinstance(pages, dict) and pages:
            return self.parse_pages(
                {url: html for url, html in pages.items() if isinstance(html, str)}
            )
        return []

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_activity_url(candidate.official_url):
            return ValidationResult(
                ok=False, reason="URL is not a Jacobs Foundation activity sheet"
            )
        return ValidationResult(ok=True)
