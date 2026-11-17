"""TED (Tenders Electronic Daily) connector — Search API v3.

Fuente: ``https://ted.europa.eu/`` (portal público de contratación de la UE).
El listado del portal es una SPA detrás de AWS WAF (toda petición plana, el
``robots.txt`` incluido, devuelve ``405`` con ``<title>Human Verification</title>``,
medido el 2026-11-17), así que **no** se scrapea HTML: se usa la API documentada.

Contrato verificado en vivo (2026-11-17)
----------------------------------------
1. ``POST https://api.ted.europa.eu/v3/notices/search`` — documentada en
   ``https://docs.ted.europa.eu/api/latest/search.html``. La propia doc dice que
   el Search API "does not require authentication": responde ``200`` sin clave.
   Se dejan igualmente los ganchos ``connector_config["api_key"]`` /
   ``TED_API_KEY`` (ver :func:`resolve_api_key`) para el día que se migre a un
   endpoint autenticado del Developer Portal; hoy la clave es opcional y **nunca**
   está escrita en el código.
2. Body (``PublicExpertSearchRequestV1``): ``query`` (expert query), ``fields``,
   ``limit``, ``page``, ``scope``. El API valida los campos de la expert query
   (``bogus-field=1`` → ``400 QUERY_UNKNOWN_FIELD``), así que la consulta se
   construye sólo con campos verificados: ``notice-type``,
   ``publication-date``, ``deadline-receipt-tender-date-lot`` y
   ``classification-cpv``.
3. ``scope: "ACTIVE"`` devuelve sólo avisos activos. Límites del API: 250 avisos
   por página y 10.000 campos por página (``fields`` × ``limit``).
4. Respuesta: ``{notices, totalNoticeCount, iterationNextToken, timedOut}``.
   Cada aviso trae ``publication-number``, ``notice-title`` (dict por idioma),
   ``buyer-name`` (dict de listas), ``buyer-country`` (ISO3),
   ``deadline-receipt-tender-date-lot`` (ISO, con offset o ``Z``),
   ``publication-date`` y ``links`` (``xml``/``pdf``/``html``/``htmlDirect``).
5. Sin ordenamiento server-side: la consulta acota por ventana de publicación
   (``window_days``, 3 por defecto) para que el conjunto quede por debajo del
   tope de candidatos. Medido con la ventana de 3 días: 71 avisos, 71 con
   ``deadline`` parseable.

Fechas: se toman del propio API, nunca del título. ``close_date`` sale de
``extract_close_date`` y ``open_date`` de ``extract_open_date`` sobre el texto
``"deadline <valor> publication <valor>"``: con las dos fechas presentes el
helper compartido asigna el mayor al cierre y el menor a la apertura. Si el
aviso no publica deadline, el candidato queda con ``close_date=None`` y la
marca ``close-date-unknown``: no se inventa una fecha.

URL oficial: ``links.html.ENG`` (ficha legible por humanos). Caveat medido:
``ted.europa.eu`` responde ``405`` + challenge AWS WAF a peticiones planas, así
que el probe de reachability del pipeline no puede validarla (ver ``risks`` del
handoff).

Política: ``robots.txt`` de ``api.ted.europa.eu`` responde ``404`` (es un host
de API, no un sitio rastreable); el del portal queda detrás del WAF. La fuente
es de reutilización explícitamente promovida por la Publications Office
("The Search API allows access to published procurement notices for analysis
and reuse"), con una petición por corrida y cadencia diaria.
"""

from __future__ import annotations

import json
import os
from datetime import date, timedelta

import structlog

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import (
    extract_close_date,
    extract_open_date,
    fetch_httpx_text,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "ted-search"
# Identidad de catálogo: el portal que reporta el documento (S1, host exacto).
BASE_URL = "https://ted.europa.eu/"
# Endpoint del Search API (documentado), host distinto al del portal.
API_URL = "https://api.ted.europa.eu/v3/notices/search"
DOCS_URL = "https://docs.ted.europa.eu/api/latest/search.html"
ENTITY = "TED — Tenders Electronic Daily (EU)"
COUNTRY = "European Union"
REGION = "Europe"
ALLOWED_NOTICE_HOSTS = ("ted.europa.eu", "www.ted.europa.eu")
CATEGORIES = ["procurement", "tenders", "european-union"]

# Tipo de aviso: contract notices (estándar y social). Los avisos de
# adjudicación/resultado no son oportunidades y quedan fuera por construcción.
NOTICE_TYPES = ("cn-standard", "cn-social")

# CPV de los sectores que cubre el radar (servicios de I+D, estudios de
# mercado, organización de eventos, agencias de viaje). Verificado contra el
# experto de TED: ``classification-cpv in (...)`` acepta códigos de 8 dígitos.
DEFAULT_CPV_CODES = (
    "73000000",  # servicios de investigación y desarrollo
    "73200000",  # servicios de consultoría en I+D
    "73300000",  # diseño y ejecución de I+D
    "79300000",  # investigación de mercados y encuestas
    "79952000",  # servicios de organización de eventos
    "63510000",  # servicios de agencias de viajes
)

# Ventana de publicación por defecto. Sin ordenamiento server-side, una ventana
# ancha devuelve miles de avisos y la página 1 queda como un corte arbitrario;
# 3 días mantiene el conjunto por debajo de MAX_CANDIDATES (medido: 71).
DEFAULT_WINDOW_DAYS = 3
MAX_CANDIDATES = 100
# 6 campos × 100 avisos = 600 << 10.000 (límite de campos por página del API).
FIELDS = (
    "publication-number",
    "notice-title",
    "buyer-name",
    "buyer-country",
    "deadline-receipt-tender-date-lot",
    "publication-date",
)

API_KEY_ENV = "TED_API_KEY"

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown — TED no publica deadline para este aviso]"
)


def resolve_api_key(connector_config: dict | None = None) -> str | None:
    """Return the optional TED API key: ``connector_config`` first, then env.

    The Search API is public today, so the key is optional. It is read from
    configuration (never from source) so a future authenticated endpoint only
    needs a key rotation, not a code change.
    """
    config = connector_config or {}
    configured = config.get("api_key")
    if isinstance(configured, str) and configured.strip():
        return configured.strip()
    from_env = os.environ.get(API_KEY_ENV, "")
    return from_env.strip() or None


def _positive_int(value: object, default: int) -> int:
    """Best-effort positive int from config; unparsable values fall back."""
    try:
        parsed = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


def build_query(
    reference_day: date,
    *,
    window_days: int = DEFAULT_WINDOW_DAYS,
    cpv_codes: tuple[str, ...] = DEFAULT_CPV_CODES,
) -> str:
    """Build the documented expert query for "recent contract notices, still open"."""
    days = _positive_int(window_days, DEFAULT_WINDOW_DAYS)
    start = reference_day - timedelta(days=days)
    notice_types = ", ".join(NOTICE_TYPES)
    cpvs = ", ".join(cpv_codes)
    return (
        f"notice-type in ({notice_types}) "
        f"AND publication-date>={start:%Y%m%d} "
        f"AND deadline-receipt-tender-date-lot>={reference_day:%Y%m%d} "
        f"AND classification-cpv in ({cpvs})"
    )


def build_payload(
    reference_day: date,
    *,
    window_days: int = DEFAULT_WINDOW_DAYS,
    cpv_codes: tuple[str, ...] = DEFAULT_CPV_CODES,
    limit: int = MAX_CANDIDATES,
) -> dict[str, object]:
    """Body of ``POST /v3/notices/search`` (verified field set)."""
    return {
        "query": build_query(reference_day, window_days=window_days, cpv_codes=cpv_codes),
        "fields": list(FIELDS),
        "limit": max(1, min(_positive_int(limit, MAX_CANDIDATES), 250, 10_000 // len(FIELDS))),
        "page": 1,
        "scope": "ACTIVE",
    }


def _first_text(value: object) -> str:
    """First non-empty string of a ``list`` / ``dict`` / ``str`` field."""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        for item in value:
            if isinstance(item, str) and item.strip():
                return item.strip()
    return ""


def _preferred_title(title: object) -> str:
    """English title when the notice has it, else the original-language one."""
    if not isinstance(title, dict):
        return ""
    for key in ("eng", "mul"):
        value = title.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    for value in title.values():
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _notice_link(links: object, publication_number: str) -> str:
    """Human-readable notice page, falling back to the canonical notice URL."""
    if isinstance(links, dict):
        for block in ("html", "htmlDirect"):
            entries = links.get(block)
            if not isinstance(entries, dict):
                continue
            for lang in ("ENG", "eng"):
                url = entries.get(lang)
                if isinstance(url, str) and url.startswith("https://ted.europa.eu/"):
                    return url
    return f"https://ted.europa.eu/en/notice/{publication_number}"


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit "unknown close date" mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    if "unknown" not in (candidate.summary or "").lower():
        candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


@register(SOURCE_KEY)
class TedSearchConnector:
    """TED contract notices through the documented Search API."""

    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(
        self,
        base_url: str | None = None,
        *,
        connector_config: dict | None = None,
        api_key: str | None = None,
        window_days: int | None = None,
        reference_day: date | None = None,
        **kwargs,
    ) -> None:
        # Extra kwargs (entity_name, default_country, …) are accepted and
        # ignored so connector_for() can build us from seed rows.
        config = dict(connector_config or {})
        self.base_url = base_url or BASE_URL
        self.connector_config = config
        self.api_key = api_key or resolve_api_key(config)
        configured_days = window_days if window_days is not None else config.get("window_days")
        self.window_days = _positive_int(configured_days, DEFAULT_WINDOW_DAYS)
        self.reference_day = reference_day

    def _today(self) -> date:
        return self.reference_day or date.today()

    def _payload(self) -> dict[str, object]:
        return build_payload(self._today(), window_days=self.window_days)

    async def fetch(self) -> RawSourceResult:
        payload = self._payload()
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if self.api_key:
            # Sólo se envía si hay clave configurada; verificado que el API
            # público sigue respondiendo 200 con el header presente.
            headers["Authorization"] = f"Bearer {self.api_key}"
        final_url, content, content_type = await fetch_httpx_text(
            API_URL,
            headers=headers,
            method="POST",
            payload=payload,
            retries=2,
            fallback_content_type="application/json",
            timeout_seconds=30,
        )
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=content,
            content_type=content_type,
            metadata={"query": payload["query"], "limit": payload["limit"]},
        )

    def parse_payload(self, payload: object) -> list[OpportunityCandidate]:
        """Parse an API response body (sync, testable, no network)."""
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except (ValueError, TypeError):
                logger.warning("ted_search_non_json_payload")
                return []
        if not isinstance(payload, dict):
            return []
        notices = payload.get("notices")
        if not isinstance(notices, list):
            logger.warning("ted_search_unexpected_payload", keys=sorted(payload)[:8])
            return []
        total = payload.get("totalNoticeCount")
        if isinstance(total, int) and total > len(notices):
            logger.info(
                "ted_search_query_capped",
                total=total,
                returned=len(notices),
                hint="narrow window_days or raise the limit",
            )

        candidates: list[OpportunityCandidate] = []
        seen: set[str] = set()
        for notice in notices:
            if not isinstance(notice, dict):
                continue
            publication_number = _first_text(notice.get("publication-number"))
            title = _preferred_title(notice.get("notice-title"))
            if not publication_number or not title:
                # Sin título no hay oportunidad legible: ruido, no candidato.
                continue
            official_url = _notice_link(notice.get("links"), publication_number)
            if official_url in seen:
                continue
            seen.add(official_url)

            deadline = _first_text(notice.get("deadline-receipt-tender-date-lot"))
            published = _first_text(notice.get("publication-date"))
            # El cierre sale SÓLO del deadline publicado: un aviso sin deadline
            # no puede tomar la fecha de publicación como cierre (el helper
            # mapea un único candidato a cierre, por eso no se le pasa solo).
            close_date = extract_close_date(f"deadline {deadline}") if deadline else None
            # La apertura es la fecha de publicación; con el par en el mismo
            # texto el helper compartido asigna la menor a la apertura.
            open_date = (
                extract_open_date(f"{deadline} {published}") if deadline and published else None
            )

            buyer = _first_text(notice.get("buyer-name"))
            buyer_country = _first_text(notice.get("buyer-country"))
            summary_bits = [f"EU procurement notice {publication_number}"]
            if buyer:
                summary_bits.append(f"buyer: {buyer}")
            if buyer_country:
                summary_bits.append(f"buyer country: {buyer_country}")
            if published:
                summary_bits.append(f"published: {published[:10]}")
            if deadline:
                summary_bits.append(f"deadline: {deadline}")
            else:
                summary_bits.append("no deadline published")

            candidate = OpportunityCandidate(
                title=title[:180],
                entity=buyer[:180] or ENTITY,
                country=COUNTRY,
                region=REGION,
                official_url=official_url,
                summary=" · ".join(summary_bits)[:700],
                categories=list(CATEGORIES),
                topics=[SOURCE_KEY],
                raw_text=" — ".join(part for part in (title, buyer) if part)[:2500],
                confidence_score=0.85,
                open_date=open_date,
                close_date=close_date,
                application_url=official_url,
                external_id=publication_number,
            )
            candidates.append(candidate)
            if len(candidates) >= MAX_CANDIDATES:
                break

        filled = thin_fill_candidates(candidates)
        return [mark_close_unknown(cand) if cand.close_date is None else cand for cand in filled]

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_payload(raw.content)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not candidate.official_url.startswith("https://ted.europa.eu/"):
            return ValidationResult(ok=False, reason="URL is not a TED notice page")
        return ValidationResult(ok=True)
