"""Funding Radar (registro abierto de convocatorias de investigación) connector.

Fuente: ``https://fundingradar.eu/``. La portada y ``/calls`` son una SPA
(157 KB de HTML con 16 enlaces de navegación y ningún enlace de detalle), así
que los selectores del listado no existen. Antes de escribir un solo selector se
probó el contrato que el propio sitio anuncia en su ``robots.txt`` y en
``/data``: *«Taking the whole list? One request, no key:
https://fundingradar.eu/data»*.

Contrato del endpoint (verificado en vivo 2026-11-17, carril A):

- ``GET /data/soon.json`` → ``200 application/json``, **582.583 bytes, 1,05 s**,
  ``{"terms", "count": 224, "omitted_no_source_url", "calls": [...]}`` y las
  224 filas con ``deadline``. Es la rebanada de "cierra en los próximos 30
  días", que es exactamente lo que necesita un radar.
- ``GET /data/open.json`` → ``200``, 5.475.000 bytes, ``count: 1194``, mismo
  esquema; 116 filas sin ``deadline`` (el esquema admite ``null``).
- Fila: ``id, source, source_ref, title, funder, programme, action_type,
  status, opens_on, deadline, budget, url, summary, scope, eligibility,
  source_licence, text_included``. Fechas en ISO ``YYYY-MM-DD``.
- ``url`` es la página **del financiador**, no de Funding Radar: la fila son
  hechos y el enlace al financiador es el dato. Por eso ``official_url`` puede
  vivir en cualquier host y ``validate()`` rechaza un enlace al propio
  agregador.

Licencia y política (leídas, no asumidas). ``robots.txt`` (200 text/plain, 734
bytes) es ``Allow: /`` con ``Disallow`` de ``/stats``, ``/review``, ``/admin/``,
``/settings/``, ``/subscribe/*`` y ``/match/confirm``; el endpoint de datos no
está cubierto. ``/licence`` es explícito: la compilación es
**CC BY-NC 4.0**, *«Read it, search it, put it in your own systems. No
conditions»*; republicación no comercial con atribución a fundingradar.eu y
reutilización comercial o sistemática de la compilación por contacto previo.
Cada fila trae ``source_licence`` y ``text_included``: **sólo se copia texto
(resumen/alcance) cuando la fila lo autoriza**, y el resto se queda en hechos
(título, financiador, programa, fechas, enlace). El conector no inventa texto
para las filas sin derecho de redistribución.

Anti-bot: detector estructural (marcador de WAF **y** cero filas JSON), nunca
por marcador solo — lección de L4. Un ``403``/HTML inesperado devuelve ``[]``,
nunca basura.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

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

SOURCE_KEY = "funding-radar"
BASE_URL = "https://fundingradar.eu/"
DATA_URL = "https://fundingradar.eu/data/soon.json"
OPEN_DATA_URL = "https://fundingradar.eu/data/open.json"
ENTITY = "Funding Radar (Scientific Network Management S.L.)"
COUNTRY = "International"
ALLOWED_DOMAINS = ("fundingradar.eu", "www.fundingradar.eu")
CATEGORIES = ["grants", "funding", "international"]

# Una corrida = un fichero. 224 filas medidas en soon.json; el techo deja aire
# para que `open.json` (1.194 filas) no desborde el presupuesto si alguien
# apunta el seed al fichero completo.
MAX_CANDIDATES = 250

CHALLENGE_MARKERS = (
    "just a moment",
    "attention required",
    "cf-browser-verification",
    "challenge-platform",
    "_incapsula_resource",
    "incap_ses_",
    "captcha-delivery",
    "request unsuccessful",
)

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = "(close date unknown — verify on the funder's page)"

_SEGMENT_SEPARATOR = " — "


def resolve_data_url(base_url: str | None) -> str:
    """Data endpoint for *base_url*: the site root resolves to ``/data/soon.json``.

    El seed guarda la URL del fichero (convención del repo para fuentes de
    datos), pero también se acepta la portada: sin esta normalización el fetch
    pediría el HTML de la SPA y no el JSON.
    """
    candidate = (base_url or DATA_URL).strip()
    if urlparse(candidate).path in ("", "/"):
        return DATA_URL
    return candidate


def is_allowed_host(url: str) -> bool:
    return (urlparse(url or "").hostname or "").lower() in ALLOWED_DOMAINS


def payload_calls(content: str) -> list[dict[str, Any]] | None:
    """``calls`` of a Funding Radar payload, or ``None`` when it is not one."""
    try:
        payload = json.loads(content or "")
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    calls = payload.get("calls")
    if not isinstance(calls, list):
        return None
    return [row for row in calls if isinstance(row, dict)]


def is_challenge_page(content: str) -> bool:
    """True when *content* is an anti-bot shell instead of the JSON payload.

    Structural on purpose: a WAF marker alone proves nothing (the script is
    injected into good pages too — measured on CAF, L4). The challenge is the
    response that carries the marker **and** no JSON row.
    """
    text = content or ""
    lowered = text.lower()
    if not any(marker in lowered for marker in CHALLENGE_MARKERS):
        return False
    return not payload_calls(text)


def close_date_from(value: object) -> datetime | None:
    """Close/open date of an ISO ``YYYY-MM-DD`` cell (None, never invented)."""
    text = clean_text(value) if isinstance(value, str) else ""
    if not text:
        return None
    return extract_close_date(text)


def text_is_redistributable(row: dict[str, Any]) -> bool:
    """True when the row carries text its source licence allows to republish."""
    return row.get("text_included") is True


def row_segments(row: dict[str, Any], *, text_allowed: bool) -> list[str]:
    """Text segments of one row, in order, without duplicates.

    Con ``text_allowed`` se suman el resumen y el alcance del financiador; sin
    él, sólo hechos (título, programa, tipo de acción, financiador). El payload
    del productor ya omite el texto cuando no puede redistribuirlo, pero la
    guarda se aplica igual: si una fila ``text_included: false`` trae texto, no
    se copia.
    """
    segments: list[str] = [clean_text(row.get("title"))]
    if text_allowed:
        segments.append(clean_text(row.get("summary")))
        scope = clean_text(row.get("scope"))
        if scope:
            segments.append(scope[:600])
    segments.extend(clean_text(row.get(key)) for key in ("programme", "action_type", "funder"))
    ordered: list[str] = []
    for segment in segments:
        if segment and segment not in ordered:
            ordered.append(segment)
    return ordered


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Marca explícita de cierre desconocido (sin fecha no hay apertura)."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    if "close date unknown" not in (candidate.summary or "").lower():
        candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}".strip()
    return candidate


def row_to_candidate(row: dict[str, Any]) -> OpportunityCandidate | None:
    """Candidate for one payload row, or ``None`` when the row is unusable."""
    title = clean_text(row.get("title"))
    url = clean_text(row.get("url"))
    if not title or not url.startswith(("http://", "https://")):
        return None
    if is_allowed_host(url):
        # La fila es un hecho con enlace al financiador; un enlace al propio
        # agregador no aporta la fuente y no se persiste.
        return None

    text_allowed = text_is_redistributable(row)
    segments = row_segments(row, text_allowed=text_allowed)
    summary = _SEGMENT_SEPARATOR.join(segments[:4])[:700] or title
    source = clean_text(row.get("source"))
    reference = clean_text(row.get("source_ref"))
    budget = row.get("budget")
    status = clean_text(row.get("status"))

    candidate = OpportunityCandidate(
        title=title[:200],
        entity=clean_text(row.get("funder")) or ENTITY,
        country=COUNTRY,
        official_url=url,
        language="en",
        summary=summary,
        categories=list(CATEGORIES),
        topics=[SOURCE_KEY, *([source] if source else [])],
        raw_text=_SEGMENT_SEPARATOR.join(segments)[:2500],
        confidence_score=0.85,
        open_date=close_date_from(row.get("opens_on")),
        close_date=close_date_from(row.get("deadline")),
        funding_amount_raw=clean_text(budget) if budget not in (None, "") else None,
        external_id=reference or (str(row.get("id")) if row.get("id") is not None else None),
        region=source or None,
    )
    if status:
        candidate.topics = [*candidate.topics, f"status-{status}"]
    if candidate.close_date is None:
        candidate = mark_close_unknown(candidate)
    return candidate


@register(SOURCE_KEY)
class FundingRadarConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL
    DATA_URL = DATA_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = resolve_data_url(base_url)

    async def fetch(self) -> RawSourceResult:
        try:
            final_url, content, content_type = await fetch_httpx_text(
                self.base_url,
                fallback_content_type="application/json",
                timeout_seconds=45,
                retries=1,
                playwright_fallback=False,
            )
        except Exception as exc:
            logger.warning("funding_radar_fetch_failed", url=self.base_url, error=str(exc))
            return RawSourceResult(
                source_key=self.source_key,
                url=self.base_url,
                content="",
                content_type="application/json",
            )
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url or self.base_url,
            content=content,
            content_type=content_type,
        )

    def parse_payload(self, content: str) -> list[OpportunityCandidate]:
        """Parse sincrónico y testeable del fichero JSON (sin red)."""
        if is_challenge_page(content):
            logger.warning("funding_radar_challenge_page", url=self.base_url)
            return []
        rows = payload_calls(content)
        if rows is None:
            logger.warning("funding_radar_payload_unparsable", url=self.base_url)
            return []
        candidates: list[OpportunityCandidate] = []
        seen: set[str] = set()
        for row in rows:
            candidate = row_to_candidate(row)
            if candidate is None or candidate.official_url in seen:
                continue
            seen.add(candidate.official_url)
            candidates.append(candidate)
            if len(candidates) >= MAX_CANDIDATES:
                break
        if not candidates:
            logger.warning("funding_radar_no_candidates", url=self.base_url)
        return thin_fill_candidates(candidates)

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_payload(raw.content)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not candidate.official_url.startswith(("http://", "https://")):
            return ValidationResult(ok=False, reason="Row URL is not absolute")
        if is_allowed_host(candidate.official_url):
            return ValidationResult(
                ok=False, reason="Row links to Funding Radar, not to the funder"
            )
        return ValidationResult(ok=True)
