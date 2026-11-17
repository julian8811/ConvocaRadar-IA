"""ICETEX / SNIBCE (Colombia) becas y créditos connector.

Fuente: ``https://snibce.icetex.gov.co/`` — SPA de JavaScript (``assets/js/*``
+ ``offers.html?offer=<id>``), así que el HTML servido **no** trae ofertas: el
listado lo pinta el navegador consultando la API interna del propio sistema.

Contrato verificado en vivo (2026-11-17) leyendo el JS del sitio
(``assets/js/environment.js`` fija el host de API y
``assets/js/search-results.js`` define el endpoint del buscador):

1. ``environment.js`` deriva ``https://snibce.icetex.gov.co/SNIBCE_API/api/``
   y añade ``?PageSize=<n>`` (``per_page``).
2. ``GET /SNIBCE_API/api/homesnibce/offers_active_search?PageSize=200``
   responde ``200`` (text/plain, 159.898 bytes) con el sobre
   ``{current_page, data[], from, to, total, …}``. Medido: ``total = 17``
   ofertas vigentes, ordenadas por cierre más próximo.
3. Cada oferta trae ``id_offers``, ``offer_name``, ``publication_date``,
   ``offer_validity_until``, ``closing_time``, ``institution``, ``cities``,
   ``type_of_offer``, ``modality``, ``level_of_education``, ``website_url``.
   La ficha del SPA es ``offers.html?offer=<id_offers>&from=buscador``
   (``search-results.js``).
4. El endpoint del home (``homesnibce/offers_active_important_list``) es un
   subconjunto destacado: se usa el del buscador, que es el listado completo.

Cierre: ``offer_validity_until`` (``2026-11-20``). Si falta o no es fecha, el
candidato se emite con ``close_date=None`` y marca ``close-date-unknown``.

Política (robots.txt, 200 text/plain, 203 bytes): prohíbe ``/js/``, ``/kendo/``,
``/admin/``, ``/login/``, ``/api/``, ``/internal/``, ``/private/``, ``/logs/``,
``/bin/`` y ``/App_Data/``. La regla ``/api/`` es de prefijo y **no** alcanza al
path servido (``/SNIBCE_API/api/…``), pero el dueño del sitio está pidiendo
explícitamente dejar su API fuera del rastreo, así que la fuente queda
``enabled: False`` en el seed hasta que un humano decida lo contrario: el
conector está completo y verificado en vivo, sólo falta el permiso. No se usa
Chromium (el JSON alcanza), así que CI no depende del navegador.
"""

from __future__ import annotations

import json
from datetime import datetime
from urllib.parse import parse_qs, urlparse

import structlog

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import (
    clean_text,
    fetch_httpx_text,
    parse_date_text,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "icetex-snibce"
BASE_URL = "https://snibce.icetex.gov.co/"
API_URL = "https://snibce.icetex.gov.co/SNIBCE_API/api/homesnibce/offers_active_search"
DETAIL_URL_TEMPLATE = "https://snibce.icetex.gov.co/offers.html?offer={offer_id}"
ENTITY = "ICETEX — SNIBCE (Sistema Nacional de Información de Becas y Créditos Educativos)"
COUNTRY = "Colombia"
ALLOWED_DOMAINS = ("snibce.icetex.gov.co",)
CATEGORIES = ["becas", "creditos-educativos", "colombia"]

# El buscador pide PageSize explícito; 200 cubre el catálogo vigente (17).
PAGE_SIZE = 200
MAX_CANDIDATES = 200

DETAIL_PATH = "/offers.html"
DETAIL_QUERY_KEY = "offer"

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown — verificar vigencia en la página oficial]"
)


def is_detail_url(url: str) -> bool:
    """True when *url* is the SPA ficha of an offer (``offers.html?offer=<id>``)."""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        return False
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    if parsed.path.rstrip("/").lower() != DETAIL_PATH:
        return False
    offer_id = (parse_qs(parsed.query).get(DETAIL_QUERY_KEY) or [""])[0]
    return offer_id.isdigit()


def detail_url(offer_id: object) -> str | None:
    """Ficha URL for an offer id, or None when the id is not usable."""
    try:
        value = int(str(offer_id).strip())
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return None
    return DETAIL_URL_TEMPLATE.format(offer_id=value)


def offers_from_payload(payload: object) -> list[dict]:
    """Return the offer list of a SNIBCE payload (``{data: [...]}`` or ``[...]``)."""
    if isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
        return []
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    return []


def _nested(item: dict, *keys: str) -> object | None:
    current: object = item
    for key in keys:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


def _nested_text(item: dict, *keys: str) -> str:
    value = _nested(item, *keys)
    return clean_text(str(value)) if isinstance(value, (str, int, float)) else ""


def offer_country(item: dict) -> str:
    return _nested_text(item, "cities", "states", "country", "country") or COUNTRY


def offer_entity(item: dict) -> str:
    return (
        _nested_text(item, "institution", "educational_institution")
        or _nested_text(item, "offerer_sec", "name")
        or _nested_text(item, "offerer", "name")
        or "ICETEX"
    )


def offer_close_date(item: dict) -> datetime | None:
    """Cierre publicado (``offer_validity_until``); nunca inventado."""
    return parse_date_text(str(item.get("offer_validity_until") or ""))


def offer_open_date(item: dict) -> datetime | None:
    return parse_date_text(
        str(item.get("validity_of_the_offer_from") or item.get("publication_date") or "")
    )


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Marca explícita de cierre desconocido (sin fecha no hay apertura)."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    if "desconocido" not in (candidate.summary or "").lower():
        candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


@register(SOURCE_KEY)
class IcetexSnibceConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL
    API_URL = API_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        url = f"{self.API_URL}?PageSize={PAGE_SIZE}"
        try:
            final_url, content, content_type = await fetch_httpx_text(
                url,
                headers={"accept": "application/json"},
                fallback_content_type="application/json",
                timeout_seconds=45,
                retries=1,
                playwright_fallback=False,
            )
        except Exception as exc:
            logger.warning("icetex_snibce_fetch_failed", url=url, error=str(exc))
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

    def parse_json(self, content: str, page_url: str) -> list[OpportunityCandidate]:
        """Parse sincrónico y testeable del payload JSON (sin red)."""
        payload: object
        try:
            payload = json.loads(content or "")
        except (TypeError, ValueError):
            # El WAF puede servir HTML de challenge en lugar del JSON: no hay
            # nada que parsear y no se emiten candidatos basura.
            logger.warning("icetex_snibce_not_json", url=page_url)
            return []
        offers = offers_from_payload(payload)
        if not offers:
            logger.warning("icetex_snibce_empty_payload", url=page_url)
            return []
        candidates: list[OpportunityCandidate] = []
        seen: set[str] = set()
        for item in offers:
            official_url = detail_url(item.get("id_offers"))
            title = clean_text(str(item.get("offer_name") or ""))
            if official_url is None or len(title) < 5 or official_url in seen:
                continue
            seen.add(official_url)
            offer_type = _nested_text(item, "type_of_offer", "type_of_offer")
            modality = _nested_text(item, "modality", "modality")
            level = _nested_text(item, "level_of_education", "level_of_education")
            knowledge = _nested_text(item, "knowledge_area", "knowledge_area")
            description = clean_text(str(item.get("offer_description") or ""))
            status = _nested_text(item, "offer_status", "offer_status")
            close_date = offer_close_date(item)
            summary_parts = [part for part in (offer_type, modality, level, knowledge) if part]
            categories = list(
                dict.fromkeys([*CATEGORIES, *[part.lower() for part in summary_parts if part]])
            )
            topics = [SOURCE_KEY] + ([status] if status else [])
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=offer_entity(item),
                    country=offer_country(item),
                    official_url=official_url,
                    language="es",
                    summary=" — ".join(summary_parts)[:700] or description[:700] or title,
                    description=description[:4000],
                    categories=categories,
                    topics=topics,
                    raw_text=" — ".join(
                        part for part in (title, offer_type, modality, level, description) if part
                    )[:2500],
                    confidence_score=0.85,
                    open_date=offer_open_date(item),
                    close_date=close_date,
                    application_url=clean_text(str(item.get("website_url") or "")) or None,
                    external_id=str(item.get("id_offers")).strip(),
                )
            )
            if len(candidates) >= MAX_CANDIDATES:
                break
        filled = thin_fill_candidates(candidates)
        return [mark_close_unknown(cand) if cand.close_date is None else cand for cand in filled]

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_json(raw.content, raw.url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(
                ok=False, reason="URL is not a SNIBCE offer page (offers.html?offer=…)"
            )
        return ValidationResult(ok=True)
