"""SSHRC — Social Sciences and Humanities Research Council (Canada).

Fuente: ``https://sshrc-crsh.canada.ca/documents/json/funding/opportunities/opportunities.js``
— módulo ES que alimenta la tabla ``#dataset-filter`` de
``/en/funding/opportunities.aspx``. Exporta ``{opportunities: [{title, desc,
link, type, amount, applicants, competitions: [{year, title, deadline,
link}]}]}`` con el plazo de cada concurso en ISO
(``2027-02-02T20:00:00``, hora de Ottawa).

Transporte (verificado en vivo, 2026-11-17): 200, ``application/javascript``,
112,4 KB, 38 oportunidades y 97 concursos. El HTML del listado (20,8 KB) se
probó primero y **se descarta**: su ``<tbody id="search-tool">`` está vacío, lo
llena ``searchTool.js`` importando este mismo módulo, así que una petición al
módulo evita el render JS.

``robots.txt`` legible (200, 5,6 KB, plantilla Gobierno de Canadá): ``Disallow``
de ``/_Images/``, ``/CRCC-CCRC/`` y cuatro dashboards, más una lista larga de
bots de IA (``Disallow: /``). ``/documents/json/`` no está cubierto y el conector
se presenta con UA de navegador y una petición diaria.

Formato: el archivo es JavaScript, no JSON (claves sin comillas, comentarios
``/* … */``, comas finales). El conector lo normaliza de forma determinista
—comentarios fuera, claves citadas, comas finales fuera— y lo parsea con
``json``; si el cuerpo no es el módulo esperado (página de error, WAF) no hay
candidatos en vez de una excepción.

Fechas: un candidato por oportunidad, con el plazo del **próximo** concurso
futuro. Una oportunidad cuyos concursos ya cerraron no produce candidato; una
oportunidad con un concurso sin plazo publicado (p. ej. "Ongoing Competition")
sale con ``close_date=None`` y la marca ``close-date-unknown``. Nunca se toma la
fecha de lanzamiento (``launchDate``) como cierre.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from urllib.parse import urljoin, urlparse

import structlog

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import (
    clean_text,
    extract_close_date,
    fetch_httpx_text,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "sshrc-canada"
BASE_URL = "https://sshrc-crsh.canada.ca/documents/json/funding/opportunities/opportunities.js"
ENTITY = "Social Sciences and Humanities Research Council (SSHRC)"
COUNTRY = "Canada"
ALLOWED_DOMAINS = (
    "sshrc-crsh.canada.ca",
    "sshrc-crsh.gc.ca",
    "www.sshrc-crsh.gc.ca",
)
CATEGORIES = ["grants", "research", "canada"]

# Ficha de convocatoria: /en/funding/opportunities/<slug>.aspx o
# /en/funding/opportunities/<slug>/<año>/competition.aspx. El listado y el
# módulo de datos quedan fuera.
DETAIL_PATH_RE = re.compile(r"^/en/funding/opportunities/.+\.aspx$")

_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.S)
_LINE_COMMENT_RE = re.compile(r"(?m)^\s*//.*$")
_UNQUOTED_KEY_RE = re.compile(r"([{,]\s*)([A-Za-z_$][\w$]*)\s*:")
_TRAILING_COMMA_RE = re.compile(r",(\s*[}\]])")
_ISO_DAY_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown -- la oportunidad no publica fecha "
    "para su próximo concurso; verificar en la ficha oficial]"
)

MAX_CANDIDATES = 60


def is_detail_url(url: str) -> bool:
    """True when *url* is an SSHRC funding-opportunity sheet."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return bool(DETAIL_PATH_RE.match(parsed.path))


def iso_day(value: object) -> str | None:
    match = _ISO_DAY_RE.match(clean_text(str(value or "")))
    return match.group(1) if match else None


def module_payload(text: str) -> dict[str, object]:
    """Normalize the ES module into JSON and parse it.

    Returns ``{}`` when the body is not the expected module, so a WAF page or an
    error document yields zero candidates instead of raising.
    """
    body = text.lstrip("\ufeff")
    body = _BLOCK_COMMENT_RE.sub("", body)
    body = _LINE_COMMENT_RE.sub("", body)
    body = re.sub(r"^\s*export\s+default\s*", "", body).strip().rstrip(";")
    body = _UNQUOTED_KEY_RE.sub(r'\1"\2":', body)
    body = _TRAILING_COMMA_RE.sub(r"\1", body)
    try:
        data = json.loads(body)
    except (json.JSONDecodeError, TypeError) as exc:
        logger.warning("sshrc_payload_not_parseable", error=str(exc))
        return {}
    return data if isinstance(data, dict) else {}


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit unknown-close mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


def localized(value: object, lang: str = "en") -> str:
    if isinstance(value, dict):
        for key in (lang, "en"):
            text = value.get(key)
            if isinstance(text, str) and text.strip():
                return clean_text(text)
        return ""
    return clean_text(str(value or ""))


def _external_id(url: str) -> str:
    """Stable id built from the sheet path.

    Todas las fichas de concurso terminan en ``competition.aspx``, así que el
    slug final no las distingue: el id conserva el path completo bajo
    ``/en/funding/opportunities/``.
    """
    path = urlparse(url).path
    for prefix in ("/en/funding/opportunities/", "/fr/financement/occasions/"):
        if path.startswith(prefix):
            path = path[len(prefix) :]
            break
    slug = path.strip("/").removesuffix(".aspx").replace("/", "-")
    return slug or path.strip("/").rsplit("/", 1)[-1]


def next_competition(
    competitions: Sequence[object], now: datetime
) -> tuple[dict[str, object] | None, bool]:
    """Pick the soonest future competition, else an undated one.

    Returns ``(competition, all_closed)``. ``(None, True)`` means every round
    already closed, so the opportunity is skipped instead of persisted with an
    expired date; ``(None, False)`` means the row simply publishes no round.
    """
    dated: list[tuple[datetime, dict[str, object]]] = []
    undated: list[dict[str, object]] = []
    past = 0
    for entry in competitions:
        if not isinstance(entry, dict):
            continue
        day = iso_day(entry.get("deadline"))
        if not day:
            undated.append(entry)
            continue
        parsed = extract_close_date(f"Deadline: {day}", allow_past=True)
        if parsed is None:
            undated.append(entry)
            continue
        if parsed >= now:
            dated.append((parsed, entry))
        else:
            past += 1
    if dated:
        dated.sort(key=lambda pair: pair[0])
        return dated[0][1], False
    if undated:
        return undated[0], False
    return None, past > 0


@register(SOURCE_KEY)
class SshrcCanadaConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        final_url, content, content_type = await fetch_httpx_text(
            self.base_url,
            fallback_content_type="application/javascript",
            timeout_seconds=30,
            retries=2,
            playwright_fallback=False,
        )
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=content,
            content_type=content_type,
        )

    def parse_payload(
        self,
        text: str,
        page_url: str,
        now: datetime | None = None,
    ) -> list[OpportunityCandidate]:
        """Offline, testable parse of the opportunities module.

        ``now`` fija el corte de "próximo concurso"; los tests lo pasan explícito
        y la corrida real usa la hora actual.
        """
        reference = now or datetime.now(UTC).replace(tzinfo=None)
        data = module_payload(text)
        rows = data.get("opportunities")
        if not isinstance(rows, list):
            return []
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, tuple[datetime | None, datetime | None]] = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            title = localized(row.get("title"))
            if len(title) < 4:
                continue
            competitions = row.get("competitions")
            competition, all_closed = next_competition(
                competitions if isinstance(competitions, list) else [], reference
            )
            if all_closed:
                # Every published round already closed: nothing to offer today.
                continue
            href = localized((competition or {}).get("link")) or localized(row.get("link"))
            if not href:
                continue
            official_url = urljoin(page_url, href)
            if not is_detail_url(official_url):
                continue
            day = iso_day((competition or {}).get("deadline"))
            close_date = extract_close_date(f"Deadline: {day}", allow_past=True) if day else None
            parts: list[str] = []
            description = localized(row.get("desc"))
            if description:
                parts.append(description)
            if competition is not None:
                round_title = localized(competition.get("title"))
                if round_title:
                    parts.append(f"Next competition: {round_title}")
                launch = localized(competition.get("launchDate"))
                if launch and not day:
                    # Se documenta como lanzamiento: nunca es la fecha de cierre.
                    parts.append(f"Launch date: {launch}")
            amount = row.get("amount")
            if isinstance(amount, dict):
                low, high = amount.get("min"), amount.get("max")
                if low or high:
                    parts.append(f"Amount: {low}–{high} CAD")
            summary = " · ".join(parts)
            authoritative[official_url] = (None, close_date)
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=ENTITY,
                    country=COUNTRY,
                    official_url=official_url,
                    summary=summary[:700] or title,
                    categories=list(CATEGORIES),
                    topics=[SOURCE_KEY],
                    raw_text=summary[:2500] or title,
                    confidence_score=0.8,
                    close_date=close_date,
                    external_id=_external_id(official_url),
                )
            )
            if len(candidates) >= MAX_CANDIDATES:
                break
        filled = thin_fill_candidates(candidates)
        restored: list[OpportunityCandidate] = []
        for candidate in filled:
            # `thin_fill` never decides a date this connector did not read from
            # its own `deadline` field: an undated round stays None (+ mark).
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
            return ValidationResult(ok=False, reason="URL is not an SSHRC opportunity sheet")
        return ValidationResult(ok=True)
