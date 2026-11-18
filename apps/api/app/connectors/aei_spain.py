"""AEI — Agencia Estatal de Investigación (España).

Fuente: ``https://www.aei.gob.es/convocatorias/buscador-convocatorias?status=1``
— vista Drupal del buscador de convocatorias filtrada por estado "Abierta". El
listado trae, por convocatoria, ``div.views-field-title`` con el enlace real a
``/convocatorias/buscador-convocatorias/<slug>`` y
``div.views-field-field-status`` ("Abierta" / "Cerrada"). La ficha publica el
rango en la fila ``<th>Plazos de solicitud</th>``, con dos
``<time datetime="2026-10-27T12:00:00Z">`` (apertura y cierre).

Transporte (verificado en vivo, 2026-11-17): listado 200, 100,2 KB, 4
convocatorias abiertas ("Mostrando 1 - 4 de 4"); ficha 200, 103,5 KB. Se
descartan dos vías: la rejilla de calendario de ``/convocatorias`` (da el día en
``td[date-date]`` pero sólo del mes en curso) y el texto del listado
("Cierre de convocatoria: Mar, 17 - 14:00"), que **no lleva año** — usarlo sería
inventar el año, así que el conector pide la ficha, que sí lo publica.

``robots.txt`` legible (200, 1,7 KB, plantilla Drupal): ``Disallow`` de
``/core/``, ``/profiles/``, ``/admin/``, ``/search/``, ``/user/…``,
``/media/oembed`` …; el buscador y las fichas no están cubiertos.

Fechas: del rango de la ficha, el máximo es el cierre y el mínimo la apertura.
Sin fila "Plazos de solicitud" el candidato sale con ``close_date=None`` y la
marca ``close-date-unknown``; nunca se promueve la fecha de publicación de la
ficha a cierre.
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
    extract_open_date,
    fetch_httpx_text,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "aei-spain"
BASE_URL = "https://www.aei.gob.es/convocatorias/buscador-convocatorias?status=1"
ENTITY = "Agencia Estatal de Investigación (AEI)"
COUNTRY = "Spain"
ALLOWED_DOMAINS = ("aei.gob.es", "www.aei.gob.es")
CATEGORIES = ["grants", "research", "spain"]

# Ficha de convocatoria: /convocatorias/buscador-convocatorias/<slug>. El
# buscador, el calendario y el archivo de ayudas concedidas quedan fuera.
DETAIL_PATH_RE = re.compile(r"^/convocatorias/buscador-convocatorias/[^/?#]+$")

# Estado que el propio buscador publica por convocatoria.
CLOSED_STATUS = "cerrada"

_ISO_DAY_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown -- la ficha no publica la fila "
    "'Plazos de solicitud'; verificar en la convocatoria oficial]"
)

MAX_CANDIDATES = 40
MAX_DETAIL_PAGES = 12


def is_detail_url(url: str) -> bool:
    """True when *url* is an AEI call sheet under the buscador."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return bool(DETAIL_PATH_RE.match(parsed.path))


def iso_day(value: str | None) -> str | None:
    match = _ISO_DAY_RE.match(clean_text(value or ""))
    return match.group(1) if match else None


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit unknown-close mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


def slug_of(url: str) -> str:
    return urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]


def application_window(html: str) -> tuple[datetime | None, datetime | None]:
    """Return ``(open_date, close_date)`` from the "Plazos de solicitud" row.

    La ficha puede publicar varios rangos (una ventana por subprograma): la
    apertura es la fecha mínima y el cierre la máxima, ambas leídas del atributo
    ``datetime`` ISO. Sin la fila no hay ventana, ni siquiera aproximada.
    """
    tree = HTMLParser(html)
    days: list[str] = []
    for row in tree.css("tr"):
        header = row.css_first("th")
        if header is None or "plazos de solicitud" not in clean_text(header.text()).lower():
            continue
        for node in row.css("time[datetime]"):
            day = iso_day(node.attributes.get("datetime"))
            if day:
                days.append(day)
    if not days:
        return None, None
    ordered = sorted(days)
    open_date = extract_open_date(f"Opening date: {ordered[0]}")
    close_date = extract_close_date(f"Deadline: {ordered[-1]}")
    return open_date, close_date


def listing_rows(listing_html: str, page_url: str) -> list[tuple[str, str]]:
    """Return ``(title, official_url)`` for every open call of the listing."""
    tree = HTMLParser(listing_html)
    rows: list[tuple[str, str]] = []
    seen: set[str] = set()
    for item in tree.css("div.view-content li"):
        anchor = item.css_first("div.views-field-title a[href]")
        if anchor is None:
            continue
        href = (anchor.attributes.get("href") or "").strip()
        if not href:
            continue
        official_url = urljoin(page_url, href)
        if not is_detail_url(official_url) or official_url in seen:
            continue
        status_node = item.css_first("div.views-field-field-status")
        status = clean_text(status_node.text()).lower() if status_node is not None else ""
        if CLOSED_STATUS in status:
            continue
        title = clean_text(anchor.text())
        if len(title) < 5:
            continue
        seen.add(official_url)
        rows.append((title, official_url))
    return rows


@register(SOURCE_KEY)
class AeiSpainConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        final_url, listing, content_type = await fetch_httpx_text(
            self.base_url,
            fallback_content_type="text/html",
            timeout_seconds=30,
            retries=2,
            playwright_fallback=False,
        )
        # The listing only publishes weekday + day/month ("Mar, 17 - 14:00"),
        # never the year, so the authoritative range comes from each call sheet.
        detail_pages: dict[str, str] = {}
        for _, url in listing_rows(listing, final_url)[:MAX_DETAIL_PAGES]:
            try:
                _, detail_html, _ = await fetch_httpx_text(
                    url,
                    fallback_content_type="text/html",
                    timeout_seconds=20,
                    retries=1,
                    playwright_fallback=False,
                )
            except Exception as exc:  # one dead sheet never sinks the run
                logger.warning("aei_detail_failed", url=url, error=str(exc))
                continue
            detail_pages[url] = detail_html
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=listing,
            content_type=content_type,
            metadata={"detail_pages": detail_pages},
        )

    def parse_html(
        self,
        listing_html: str,
        page_url: str,
        detail_pages: dict[str, str] | None = None,
    ) -> list[OpportunityCandidate]:
        """Offline, testable parse of the buscador plus its sheets."""
        details = detail_pages or {}
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, tuple[datetime | None, datetime | None]] = {}
        for title, official_url in listing_rows(listing_html, page_url)[:MAX_CANDIDATES]:
            detail_html = details.get(official_url) or ""
            open_date, close_date = application_window(detail_html) if detail_html else (None, None)
            summary = title
            if detail_html:
                body = clean_text(HTMLParser(detail_html).text())
                if body:
                    summary = body[:700]
            authoritative[official_url] = (open_date, close_date)
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=ENTITY,
                    country=COUNTRY,
                    official_url=official_url,
                    summary=summary or title,
                    categories=list(CATEGORIES),
                    topics=[SOURCE_KEY],
                    raw_text=summary[:2500] or title,
                    confidence_score=0.78,
                    open_date=open_date,
                    close_date=close_date,
                    external_id=slug_of(official_url),
                )
            )
        filled = thin_fill_candidates(candidates)
        restored: list[OpportunityCandidate] = []
        for candidate in filled:
            # `thin_fill` never decides a date this connector did not read from
            # the sheet's own "Plazos de solicitud" row: without it, None (+ mark).
            open_date, close_date = authoritative.get(candidate.official_url, (None, None))
            candidate.open_date = open_date
            candidate.close_date = close_date
            restored.append(mark_close_unknown(candidate) if close_date is None else candidate)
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
        if not is_detail_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not an AEI call sheet")
        return ValidationResult(ok=True)
