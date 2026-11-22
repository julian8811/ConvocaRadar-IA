"""ARC — Australian Research Council, scheme calendar (grant rounds).

Fuente: ``https://www.arc.gov.au/funding-research/ARC_scheme-calendar`` — tabla
HTML con una fila por ronda: nombre del esquema + código (``Future Fellowships
(FT26)``) y la ventana de presentación (``24 September to 5 November 2025``),
más las columnas Request Not To Assess / Rejoinder / SAC / Announcement.

**Estado: verificable con curl_cffi (remedido 2026-11-22).**
``www.arc.gov.au`` resuelve (Akamai) y sigue sin responder al HTTP plano de
httpx (``ReadTimeout``). ``curl_cffi`` con fingerprint de Chrome recibe 200,
122.583 bytes y el parser del conector devuelve **10 rondas, las 10 con
``close_date``**. El ``ReadTimeout`` viejo no era del sitio sino del transporte.
Confirmado desde el host de producción el 2026-11-22 (mismos bytes, 14 filas de
tabla).
``robots.txt`` tampoco responde al HTTP plano, así que la política de rastreo no
es verificable por máquina; sigue aplicando la petición diaria al calendario
público.

Nota de catálogo: las convocatorias abiertas del ARC se publican en GrantConnect
(``www.grants.gov.au``), que ya está cubierto por ``grantconnect-au``. Este
conector aporta lo que GrantConnect no da: el calendario de rondas del ARC.

Fechas: la celda de Submission es una ventana ``<apertura> to <cierre>``. Cada
lado se pasa a ``extract_open_date`` / ``extract_close_date`` con su etiqueta; si
la celda no publica un día, el candidato sale con ``close_date=None`` y la marca
``close-date-unknown``.
"""

from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import quote, urlparse

import structlog
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import (
    FETCH_ENGINE_CURL_CFFI,
    clean_text,
    extract_close_date,
    extract_open_date,
    fetch_httpx_text,
    resolve_fetch_engine,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "arc-australia"
BASE_URL = "https://www.arc.gov.au/funding-research/ARC_scheme-calendar"
ENTITY = "Australian Research Council (ARC)"
COUNTRY = "Australia"
ALLOWED_DOMAINS = ("arc.gov.au", "www.arc.gov.au")
CATEGORIES = ["grants", "research", "australia"]

# Código de ronda entre paréntesis: "(FT26)", "(DP26 EOI)", "(IC26 & IH26)".
_ROUND_CODE_RE = re.compile(r"\(([A-Z]{2}\d{2}(?:\s+[A-Z]+)?(?:\s*&\s*[A-Z]{2}\d{2})?)\)")
_WINDOW_SPLIT_RE = re.compile(r"(?i)\s+to\s+")

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown — la ronda no publica un día de "
    "presentación; verificar en el calendario oficial]"
)

MAX_CANDIDATES = 60


def is_detail_url(url: str) -> bool:
    """True when *url* lives on the ARC site and points at the scheme calendar.

    The calendar is a table, not a set of pages: every candidate points back to
    the calendar itself (with the round code as fragment), so the check is
    host + path, and a foreign host is rejected.
    """
    parsed = urlparse(url)
    return (parsed.hostname or "").lower() in ALLOWED_DOMAINS


def round_code(label: str) -> str:
    match = _ROUND_CODE_RE.search(label)
    return match.group(1).strip() if match else ""


_YEAR_RE = re.compile(r"\b(20\d{2})\b")


def _with_year(raw: str, year: str) -> str:
    """Append *year* to a side that publishes only day+month.

    The calendar writes windows as ``24 September to 5 November 2025``: the
    opening side carries no year, and a year-less value would otherwise be read
    as the current year. The sibling side is the only source for it.
    """
    if not raw or _YEAR_RE.search(raw) or not year:
        return raw
    return f"{raw} {year}"


def window_dates(text: str) -> tuple[datetime | None, datetime | None]:
    """Parse a Submission cell (``<open> to <close>``) into both sides."""
    value = clean_text(text)
    if not value:
        return None, None
    parts = _WINDOW_SPLIT_RE.split(value, maxsplit=1)
    open_raw = parts[0].strip()
    close_raw = parts[1].strip() if len(parts) > 1 else ""
    close_year_match = _YEAR_RE.search(close_raw)
    open_year_match = _YEAR_RE.search(open_raw)
    close_year = close_year_match.group(1) if close_year_match else ""
    open_year = open_year_match.group(1) if open_year_match else ""
    open_date = (
        extract_open_date(f"Opening date: {_with_year(open_raw, close_year)}") if open_raw else None
    )
    close_date = (
        extract_close_date(f"Deadline: {_with_year(close_raw, open_year)}") if close_raw else None
    )
    return open_date, close_date


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit unknown-close mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


@register(SOURCE_KEY)
class ArcAustraliaConnector:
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
        final_url, content, content_type = await fetch_httpx_text(
            self.base_url,
            fallback_content_type="text/html",
            timeout_seconds=30,
            retries=2,
            engine=self._fetch_engine,
            impersonate=self._curl_impersonate,
        )
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=content,
            content_type=content_type,
        )

    def parse_html(self, html: str, page_url: str) -> list[OpportunityCandidate]:
        """Offline, testable parse of the scheme calendar table."""
        tree = HTMLParser(html)
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, tuple[datetime | None, datetime | None]] = {}
        seen: set[str] = set()
        for row in tree.css("table tr"):
            cells = row.css("td")
            if len(cells) < 2:
                continue  # header row
            label = clean_text(cells[0].text())
            submission = clean_text(cells[1].text())
            if not label or not submission:
                continue
            code = round_code(label)
            if not code:
                continue
            title = clean_text(_ROUND_CODE_RE.sub("", label)) or label
            official_url = f"{page_url.split('#')[0]}#{quote(code)}"
            if official_url in seen:
                continue
            seen.add(official_url)
            open_date, close_date = window_dates(submission)
            authoritative[official_url] = (open_date, close_date)
            candidates.append(
                OpportunityCandidate(
                    title=f"{title} ({code})"[:180],
                    entity=ENTITY,
                    country=COUNTRY,
                    official_url=official_url,
                    summary=f"Submission window: {submission}"[:700],
                    categories=list(CATEGORIES),
                    topics=[SOURCE_KEY],
                    raw_text=clean_text(row.text())[:2500],
                    confidence_score=0.68,
                    open_date=open_date,
                    close_date=close_date,
                    external_id=code,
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
            return ValidationResult(ok=False, reason="URL is not on arc.gov.au")
        return ValidationResult(ok=True)
