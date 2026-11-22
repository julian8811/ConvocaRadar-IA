"""Canada research funding calendar connector.

Fuente: ``https://www.canada.ca/en/research-coordinating-committee/program-calendar.html``
— calendario integrado de las agencias federales de investigación (CIHR,
NSERC, SSHRC, CFI). Una sola tabla HTML servida (66 filas medidas 2026-11-17):

========================  ============================
Agencies                  Program/award
Letter of intent deadline Application deadline
========================  ============================

Cada fila trae el enlace a la ficha del programa, en cuatro hosts distintos
(``nserc-crsng.canada.ca``, ``sshrc-crsh.canada.ca``,
``www.nserc-crsng.gc.ca``, ``www.researchnet-recherchenet.ca``), y tres filas
no traen enlace: esas se descartan (sin ``official_url`` no hay ficha que
validar) en vez de inventar una URL.

Transporte (remedido 2026-11-22): el HTTP plano de httpx **no recibe
respuesta** de Akamai — el handshake TLS termina bien y el servidor nunca
devuelve un byte (``ReadTimeout``, también en ``/robots.txt``). ``curl_cffi``
con fingerprint de Chrome sí recibe 200 y la tabla SSR completa (41.969 bytes,
112 enlaces): ``parse_html`` devuelve 59 candidatos, 37 con cierre. Por eso el
fetch es **estático con curl_cffi y render como respaldo**: la tabla viaja en el
HTML, así que el slot único de Playwright ya no se gasta en esta fuente. Si el
estático no trae filas (o la dependencia falta), se intenta el navegador; en CI
sin Chromium el conector degrada sin excepción y no inventa candidatos.
Confirmado desde el host de producción (2026-11-22): mismos 41.969 bytes y 66
filas.

Cierre: la columna *Application deadline* manda, la de *Letter of intent* es
el respaldo. El sitio publica cuatro formas de fecha —``2026-11-24``,
``03-Dec-26``, la concatenación de dos convocatorias en una celda
(``2026-03-042025-09-10``) y prosa (``No deadline``, ``Open``,
``Varies by institution``, ``Contact the sponsoring organization``)—: sólo las
dos primeras producen ``close_date``; el resto queda ``None`` con la marca
``close-date-unknown``. Nunca se inventa una fecha.

Política: ``robots.txt`` de ``www.canada.ca`` tampoco responde desde esta red
(bloqueo de transporte, no de política), así que la política no es verificable
por máquina; se asume la página pública del calendario con una petición diaria.
"""

from __future__ import annotations

from datetime import datetime
from urllib.parse import parse_qs, urljoin, urlparse

import structlog
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import (
    BROWSER_UA,
    FETCH_ENGINE_CURL_CFFI,
    clean_text,
    extract_close_date,
    fetch_httpx_text,
    parse_date_text,
    render_page_html,
    resolve_fetch_engine,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "canada-research-calendar"
BASE_URL = "https://www.canada.ca/en/research-coordinating-committee/program-calendar.html"
ENTITY = "Government of Canada — research funding agencies"
COUNTRY = "Canada"
# Hosts que el calendario usa para las fichas de programa (medidos en la tabla).
ALLOWED_DOMAINS = (
    "www.canada.ca",
    "canada.ca",
    "nserc-crsng.canada.ca",
    "sshrc-crsh.canada.ca",
    "www.nserc-crsng.gc.ca",
    "www.researchnet-recherchenet.ca",
)
CATEGORIES = ["grants", "research", "canada"]

TABLE_SELECTOR = "table#dataset-filter"
ROW_SELECTOR = "table#dataset-filter tbody tr"

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown — verificar vigencia en la página oficial]"
)

MAX_CANDIDATES = 120


def is_detail_url(url: str) -> bool:
    """True when *url* is a program ficha on one of the calendar's hosts."""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        return False
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    # La propia página del calendario no es una ficha.
    if parsed.path.rstrip("/").lower().endswith("/program-calendar.html"):
        return False
    # Un host desnudo no es una ficha.
    return parsed.path not in ("", "/")


def close_date_from(text: str | None) -> datetime | None:
    """Close date of a deadline cell (or None, never invented)."""
    value = clean_text(text)
    if not value:
        return None
    return extract_close_date(value) or parse_date_text(value)


def _node_text(node) -> str:
    return clean_text(node.text()) if node is not None else ""


def external_id_for(url: str) -> str | None:
    """Stable id: the ``prog`` query param when present, else the last segment."""
    parsed = urlparse(url)
    prog = (parse_qs(parsed.query).get("prog") or [""])[0]
    if prog:
        return f"prog-{prog}"
    segment = parsed.path.rstrip("/").rsplit("/", 1)[-1]
    segment = segment.rsplit(".", 1)[0]
    return segment or None


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Marca explícita de cierre desconocido (sin fecha no hay apertura)."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    if "desconocido" not in (candidate.summary or "").lower():
        candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


@register(SOURCE_KEY)
class CanadaResearchCalendarConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL
    FETCH_ENGINE = FETCH_ENGINE_CURL_CFFI

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and used only for the per-source fetch-engine override.
        self.base_url = base_url or BASE_URL
        self._fetch_engine, self._curl_impersonate = resolve_fetch_engine(
            kwargs.get("connector_config"), default_engine=self.FETCH_ENGINE
        )

    async def fetch(self) -> RawSourceResult:
        static = await self._fetch_static()
        if static is not None and self._has_calendar_rows(static.content):
            return static
        rendered = await self._fetch_rendered()
        if rendered is not None:
            return rendered
        return static or RawSourceResult(
            source_key=self.source_key,
            url=self.base_url,
            content="",
            content_type="text/html",
        )

    @staticmethod
    def _has_calendar_rows(content: str) -> bool:
        """True when the static body already carries the calendar table."""
        return bool(HTMLParser(content or "").css(ROW_SELECTOR))

    async def _fetch_static(self) -> RawSourceResult | None:
        """Static path (curl_cffi by default). ``None`` means "use the browser"."""
        try:
            final_url, content, content_type = await fetch_httpx_text(
                self.base_url,
                fallback_content_type="text/html",
                timeout_seconds=45,
                retries=1,
                playwright_fallback=False,
                engine=self._fetch_engine,
                impersonate=self._curl_impersonate,
            )
        except Exception as exc:
            logger.warning(
                "canada_calendar_static_failed", url=self.base_url, error=str(exc)[:300]
            )
            return None
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=content,
            content_type=content_type,
        )

    async def _fetch_rendered(self) -> RawSourceResult | None:
        """Render-first path. ``None`` means "no browser": use the httpx path."""
        try:
            final_url, content, content_type = await render_page_html(
                self.base_url,
                wait_until="domcontentloaded",
                wait_selector=ROW_SELECTOR,
                wait_selector_timeout_ms=25000,
                post_wait_ms=500,
                user_agent=BROWSER_UA,
            )
        except Exception as exc:
            logger.warning("canada_calendar_render_unavailable", url=self.base_url, error=str(exc))
            return None
        if not content:
            return None
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=content,
            content_type=content_type,
        )

    def parse_html(self, html: str, page_url: str) -> list[OpportunityCandidate]:
        """Parse sincrónico y testeable del calendario (sin red)."""
        tree = HTMLParser(html or "")
        rows = tree.css(ROW_SELECTOR)
        if not rows:
            logger.warning("canada_calendar_table_missing", url=page_url)
            return []
        candidates: list[OpportunityCandidate] = []
        seen: set[str] = set()
        skipped_no_link = 0
        for row in rows:
            cells = row.css("td")
            if len(cells) < 4:
                continue
            program_cell = cells[1]
            anchor = program_cell.css_first("a[href]")
            if anchor is None:
                # Tres filas del calendario no enlazan la ficha: sin URL
                # verificable no se emite candidato (nunca se inventa una).
                skipped_no_link += 1
                continue
            href = (anchor.attributes.get("href") or "").strip()
            if not href:
                skipped_no_link += 1
                continue
            official_url = urljoin(page_url, href)
            if official_url in seen:
                continue
            if not is_detail_url(official_url):
                logger.warning(
                    "canada_calendar_unexpected_host",
                    url=official_url,
                    host=urlparse(official_url).hostname,
                )
                continue
            seen.add(official_url)
            title = _node_text(anchor) or _node_text(program_cell)
            if len(title) < 4:
                continue
            agency = _node_text(cells[0])
            loi_deadline = _node_text(cells[2])
            application_deadline = _node_text(cells[3])
            # La fecha de postulación manda; la de carta de intención respalda.
            close_date = close_date_from(application_deadline) or close_date_from(loi_deadline)
            summary_parts = [
                part
                for part in (
                    title,
                    agency,
                    f"LOI: {loi_deadline}" if loi_deadline else "",
                    f"Cierre: {application_deadline}" if application_deadline else "",
                )
                if part
            ]
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=agency or ENTITY,
                    country=COUNTRY,
                    official_url=official_url,
                    language="en",
                    summary=" — ".join(summary_parts)[:700] or title,
                    categories=list(CATEGORIES),
                    topics=[SOURCE_KEY],
                    raw_text=" — ".join(
                        part for part in (title, agency, loi_deadline, application_deadline) if part
                    )[:2500],
                    confidence_score=0.75,
                    close_date=close_date,
                    external_id=external_id_for(official_url),
                )
            )
            if len(candidates) >= MAX_CANDIDATES:
                break
        if skipped_no_link:
            logger.info("canada_calendar_rows_without_link", count=skipped_no_link, url=page_url)
        if not candidates:
            logger.warning("canada_calendar_no_candidates", url=page_url)
        filled = thin_fill_candidates(candidates)
        return [mark_close_unknown(cand) if cand.close_date is None else cand for cand in filled]

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_html(raw.content, raw.url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(
                ok=False, reason="URL is not a program page of the Canadian calendar"
            )
        return ValidationResult(ok=True)
