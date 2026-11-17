"""HALO (halo.science) open requests connector — JSON propio, mismo host.

Fuente del documento: ``https://www.halo.science/``. La portada es un sitio
Webflow de marketing (sin listado), pero el marketplace de retos que la propia
portada enlaza (``/marketplace/requests``) se alimenta de un endpoint JSON
**del mismo host**:

    GET https://www.halo.science/requests/marketplace?options={"search_filter":[]}

Medido en vivo (2026-11-17): ``200 application/json`` 428.905 bytes en ~1 s con
611 ``requests``; cada item trae ``slug``, ``title``, ``use_case``,
``requestable.launch_date`` y ``requestable.deadline`` en ISO con offset
(``2026-11-20T15:55:06.289-05:00``) y ``company.private_alias``. El parámetro
``options`` es obligatorio (sin él: ``400 {"success":false,"error":"Parameter
options is required"}``); ``{}`` devuelve ``500``, así que se manda la forma
mínima medida, ``{"search_filter": []}``.

Contrato descubierto con captura de navegador real detrás de mitmproxy
(carril B del runbook): la XHR que dispara ``/marketplace/requests`` al montar
la página es exactamente esa, sin token ni cookie de sesión.

Cierre: se parsea el ISO tal cual (``datetime.fromisoformat``) y se guarda en
UTC naive, la convención de la columna ``Opportunity.close_date``. Sólo se
emiten retos ``enabled`` con ``deadline`` en el futuro (el endpoint devuelve
también los vencidos: 611 en total). Sin deadline → ``close_date=None`` +
marca ``close-date-unknown``.

Política: ``robots.txt`` (395 bytes, ``200 text/plain``) no prohíbe nada (el
``Disallow: /`` está comentado) y publica dos sitemaps; ``/requests/marketplace``
no está cubierto. 1 petición por corrida diaria, sin login ni datos personales.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from urllib.parse import urlencode, urlparse

import structlog

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import (
    clean_text,
    fetch_httpx_text,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "halo-science"
BASE_URL = "https://www.halo.science/"
ENDPOINT = "https://www.halo.science/requests/marketplace"
DETAIL_URL = "https://www.halo.science/request_for_solutions/{slug}"
ENTITY = "HALO (open innovation marketplace)"
COUNTRY = "International"
ALLOWED_DOMAINS = ("halo.science", "www.halo.science")
CATEGORIES = ["innovation", "technology-sourcing", "open-innovation"]

# Forma mínima aceptada por el endpoint (medida: `{}` → 500, sin param → 400).
OPTIONS = {"search_filter": []}

CHALLENGE_MARKERS = (
    "just a moment",
    "attention required",
    "cf-browser-verification",
    "challenge-platform",
    "<!doctype html",
    "<html",
)

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = "(close date unknown — verify on the request page)"

MAX_CANDIDATES = 120


def endpoint_url(base_url: str | None = None) -> str:
    """Marketplace JSON URL for *base_url* (the seed row may override the host)."""
    base = (base_url or BASE_URL).rstrip("/")
    parsed = urlparse(base)
    root = f"{parsed.scheme}://{parsed.netloc}"
    return f"{root}/requests/marketplace?{urlencode({'options': json.dumps(OPTIONS)})}"


def is_detail_url(url: str) -> bool:
    parsed = urlparse(url or "")
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return parsed.path.startswith("/request_for_solutions/")


def is_challenge_page(content: str) -> bool:
    """True when the response is an HTML shell instead of the marketplace JSON."""
    text = (content or "").strip()
    if not text:
        return False
    try:
        payload = json.loads(text)
    except (ValueError, TypeError):
        lowered = text[:4000].lower()
        return any(marker in lowered for marker in CHALLENGE_MARKERS)
    # JSON válido pero sin la clave del contrato ({"success": false, ...}).
    return isinstance(payload, dict) and "requests" not in payload


def _parse_iso(value: object) -> datetime | None:
    """Parse an ISO datetime with offset into naive UTC; ``None`` on garbage."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(UTC).replace(tzinfo=None)
    return parsed


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    if "close date unknown" not in (candidate.summary or "").lower():
        candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}".strip()
    return candidate


def _company_name(item: dict) -> str:
    company = item.get("company") or {}
    alias = clean_text(company.get("private_alias")) if isinstance(company, dict) else ""
    if alias and alias.lower() not in {"private company", "confidential"}:
        return f"{ENTITY} — {alias}"
    return f"{ENTITY} — confidential client"


def parse_request(item: dict, now: datetime | None = None) -> OpportunityCandidate | None:
    """Candidate for one ``requests[]`` item, or ``None`` when not actionable."""
    if not isinstance(item, dict) or item.get("enabled") is False:
        return None
    title = clean_text(item.get("title"))
    slug = clean_text(item.get("slug"))
    if not title or not slug:
        return None
    raw_requestable = item.get("requestable")
    requestable: dict = raw_requestable if isinstance(raw_requestable, dict) else {}
    deadline = _parse_iso(requestable.get("deadline"))
    launch = _parse_iso(requestable.get("launch_date"))
    reference_now = now or datetime.now(UTC).replace(tzinfo=None)
    if deadline is not None and deadline < reference_now:
        # El endpoint devuelve también los retos vencidos: no son convocatorias.
        return None
    use_case = clean_text(item.get("use_case")).replace("_", " ").lower()
    kind = clean_text(item.get("requestable_type"))
    summary_parts = [
        part
        for part in (
            f"Use case: {use_case}" if use_case else "",
            f"Type: {kind}" if kind else "",
            f"Deadline: {deadline.date().isoformat()}" if deadline else "",
        )
        if part
    ]
    candidate = OpportunityCandidate(
        title=title[:200],
        entity=_company_name(item),
        country=COUNTRY,
        official_url=DETAIL_URL.format(slug=slug),
        language="en",
        summary=" — ".join(summary_parts)[:700] or title,
        categories=list(CATEGORIES) + ([kind] if kind else []),
        topics=[SOURCE_KEY],
        raw_text=" — ".join(part for part in (title, use_case, kind) if part)[:2500],
        confidence_score=0.75,
        open_date=launch,
        close_date=deadline,
        external_id=str(item.get("id") or slug),
    )
    if deadline is None:
        candidate = mark_close_unknown(candidate)
    return candidate


@register(SOURCE_KEY)
class HaloScienceConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        url = endpoint_url(self.base_url)
        final_url, content, content_type = await fetch_httpx_text(
            url,
            headers={"Accept": "application/json"},
            fallback_content_type="application/json",
            timeout_seconds=45,
            retries=1,
            playwright_fallback=False,
        )
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=content,
            content_type=content_type,
        )

    def parse_payload(
        self, payload: str, now: datetime | None = None
    ) -> list[OpportunityCandidate]:
        """Parse sincrónico y testeable del JSON del marketplace (sin red)."""
        if is_challenge_page(payload):
            logger.warning("halo_science_unexpected_payload", url=ENDPOINT)
            return []
        try:
            data = json.loads(payload)
        except (ValueError, TypeError):
            logger.warning("halo_science_invalid_json", url=ENDPOINT)
            return []
        items = data.get("requests") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return []
        candidates: list[OpportunityCandidate] = []
        seen: set[str] = set()
        for item in items:
            candidate = parse_request(item, now=now)
            if candidate is None or candidate.official_url in seen:
                continue
            seen.add(candidate.official_url)
            candidates.append(candidate)
        candidates.sort(key=lambda cand: (cand.close_date or datetime.max, cand.title))
        return thin_fill_candidates(candidates)[:MAX_CANDIDATES]

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_payload(raw.content)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not a HALO request page")
        return ValidationResult(ok=True)
