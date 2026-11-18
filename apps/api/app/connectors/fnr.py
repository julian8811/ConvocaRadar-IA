"""FNR — Fonds National de la Recherche (Luxembourg).

Fuente: ``https://www.fnr.lu/wp-json/fnr/funding`` — endpoint REST propio del
sitio (namespace ``fnr``) que devuelve ``{"fundingInstruments": [...],
"categories": [...], "career_stages": [...]}``. Cada instrumento trae
``permalink``, ``title``, ``status`` (``Open``/``Closed``), ``deadline``
(``25-11-2026 14:00``, dd-mm-aaaa), ``deadline_2`` (segunda fase), ``start_date``
y la etapa de carrera.

Transporte (verificado en vivo, 2026-11-17): 200, ``application/json``, 20,7 KB,
27 instrumentos de los cuales 3 ``Open``. El listado HTML
(``/funding-instruments/``, 227 KB) se probó primero y **se descarta**: la grilla
de instrumentos es un componente Alpine que pinta ``[[ instrument.deadline ]]``
desde este mismo endpoint, así que el HTML no publica fechas. Cada ficha
(``/funding-instruments/<slug>/``) sí publica "Deadline for submissions is …"
pero son 28 fichas por corrida; el endpoint entrega el mismo dato en una sola
petición.

``robots.txt`` legible (200, 2,6 KB): ``User-agent: *`` → ``Allow: /``, con
``Content-Signal: search=yes,ai-train=no,use=reference`` y una lista larga de
bots de IA bloqueados (GPTBot, ClaudeBot, CCBot, …). El conector se presenta con
UA de navegador, no reclama entrenamiento y hace una petición diaria, que es uso
de referencia. ``/wp-json/`` no está excluido.

Fechas: ``deadline`` es el cierre autoritativo y ``start_date`` la apertura, tal
como los nombra el propio endpoint. ``deadline_2`` (segunda fase) se documenta en
el resumen, nunca se usa como cierre. Un instrumento abierto sin ``deadline``
(``INTER``) sale con ``close_date=None`` y la marca ``close-date-unknown``.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from urllib.parse import urlparse

import structlog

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

SOURCE_KEY = "fnr-luxembourg"
BASE_URL = "https://www.fnr.lu/wp-json/fnr/funding"
ENTITY = "Fonds National de la Recherche (FNR)"
COUNTRY = "Luxembourg"
ALLOWED_DOMAINS = ("fnr.lu", "www.fnr.lu")
CATEGORIES = ["grants", "research", "luxembourg"]

# Ficha de instrumento: /funding-instruments/<slug>/. El listado, el endpoint y
# el portal de solicitudes (grants.fnr.lu) quedan fuera.
DETAIL_PATH_RE = re.compile(r"^/funding-instruments/[^/]+/$")

# El endpoint clasifica por su cuenta; sólo se descarta lo que declara cerrado.
# Cualquier estado nuevo se conserva en vez de desaparecer en silencio.
CLOSED_STATUSES = frozenset({"closed"})

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown — el instrumento está abierto sin "
    "fecha de cierre publicada (convocatoria permanente); verificar en la ficha "
    "oficial]"
)

MAX_CANDIDATES = 60

# ``deadline`` / ``start_date`` llegan como dd-mm-aaaa HH:MM.
_DMY_RE = re.compile(r"^(\d{1,2})-(\d{1,2})-(\d{4})")


def is_detail_url(url: str) -> bool:
    """True when *url* is an FNR funding-instrument sheet."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return bool(DETAIL_PATH_RE.match(parsed.path))


def iso_day(value: object) -> str | None:
    """Rewrite ``25-11-2026 14:00`` as ``2026-11-25``; ``None`` when absent.

    El endpoint usa dd-mm-aaaa y el extractor compartido espera un día
    inequívoco: la normalización es determinista y se hace antes de delegar la
    decisión (y el guard de año) en ``extract_*_date``.
    """
    text = clean_text(str(value or ""))
    match = _DMY_RE.match(text)
    if not match:
        return None
    day, month, year = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return None
    return f"{year:04d}-{month:02d}-{day:02d}"


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit unknown-close mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


def slug_of(url: str) -> str:
    return urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]


def instrument_rows(payload: str) -> list[dict[str, object]]:
    """Return the ``fundingInstruments`` list, or ``[]`` on a non-JSON body.

    A WAF/interstitial page is HTML, so decoding fails: the run yields nothing
    instead of crashing (and never fabricates a candidate from markup).
    """
    try:
        data = json.loads(payload)
    except (json.JSONDecodeError, TypeError) as exc:
        logger.warning("fnr_payload_not_json", error=str(exc))
        return []
    if not isinstance(data, dict):
        return []
    rows = data.get("fundingInstruments")
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


def category_names(row: dict[str, object]) -> list[str]:
    names: list[str] = []
    raw = row.get("categories")
    if isinstance(raw, list):
        for entry in raw:
            if isinstance(entry, dict):
                name = clean_text(str(entry.get("name") or ""))
                if name:
                    names.append(name)
    return names


def contract_dates(row: dict[str, object]) -> tuple[datetime | None, datetime | None]:
    """Return ``(open_date, close_date)`` from the endpoint's own fields."""
    close_day = iso_day(row.get("deadline"))
    open_day = iso_day(row.get("start_date"))
    close_date = extract_close_date(f"Deadline: {close_day}") if close_day else None
    open_date = extract_open_date(f"Opening date: {open_day}") if open_day else None
    return open_date, close_date


@register(SOURCE_KEY)
class FnrLuxembourgConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        final_url, payload, content_type = await fetch_httpx_text(
            self.base_url,
            fallback_content_type="application/json",
            timeout_seconds=30,
            retries=2,
            playwright_fallback=False,
        )
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=payload,
            content_type=content_type,
        )

    def parse_payload(self, payload: str, page_url: str) -> list[OpportunityCandidate]:
        """Offline, testable parse of the ``fnr/funding`` endpoint."""
        rows = instrument_rows(payload)
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, tuple[datetime | None, datetime | None]] = {}
        seen: set[str] = set()
        for row in rows:
            status = clean_text(str(row.get("status") or "")).lower()
            if status in CLOSED_STATUSES:
                continue
            official_url = str(row.get("permalink") or "").strip()
            if not is_detail_url(official_url) or official_url in seen:
                continue
            title = clean_text(str(row.get("title") or ""))
            if len(title) < 2:
                continue
            seen.add(official_url)
            open_date, close_date = contract_dates(row)
            parts: list[str] = [f"FNR funding instrument: {title}"]
            tags = category_names(row)
            if tags:
                parts.append("Categories: " + ", ".join(tags))
            career = row.get("career_stage")
            if isinstance(career, dict):
                label = clean_text(str(career.get("label") or ""))
                if label:
                    parts.append(f"Career stage: {label}")
            start_day = iso_day(row.get("start_date"))
            if start_day:
                parts.append(f"Opening date: {start_day}")
            phase_two = iso_day(row.get("deadline_2"))
            if phase_two:
                parts.append(f"Second deadline (phase 2): {phase_two}")
            summary = " · ".join(parts)
            authoritative[official_url] = (open_date, close_date)
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=ENTITY,
                    country=COUNTRY,
                    official_url=official_url,
                    summary=summary[:700],
                    categories=list(CATEGORIES),
                    topics=[SOURCE_KEY, *tags],
                    raw_text=summary[:2500],
                    confidence_score=0.78,
                    open_date=open_date,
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
            # its own date fields: an instrument without a deadline stays None.
            open_date, close_date = authoritative.get(candidate.official_url, (None, None))
            candidate.open_date = open_date
            candidate.close_date = close_date
            restored.append(mark_close_unknown(candidate) if close_date is None else candidate)
        return restored

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_payload(raw.content, raw.url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not an FNR funding instrument")
        return ValidationResult(ok=True)
