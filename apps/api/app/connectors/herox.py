"""HeroX open challenges connector — JSON propio del mismo host.

El listado público ``https://www.herox.com/crowdsourcing-projects`` es una SPA
React: 95.551 bytes de HTML **sin una sola tarjeta**. La captura con navegador
real detrás de mitmproxy (carril B del runbook) mostró la XHR que alimenta el
listado, y esa XHR es del **mismo host**:

    GET https://www.herox.com/async/api-internals/public/challenge/search
        ?page=1&page_size=50&order=popularity&stage=enter

Medido en vivo (2026-11-17) con fetch plano (sin navegador ni token):

- ``stage=enter`` filtra a los retos con envío abierto: ``count`` 53 de 682
  totales (682 incluye ``Won``, ``Judging Closed``, ``Registration Closed``…).
  Sin ``stage`` el endpoint devuelve las 682 en todas las etapas.
- ``page_size`` se recorta a 50, de ahí las 2 páginas.
- Cada item trae ``title``, ``url`` (``https://www.herox.com/<slug>``),
  ``creator_title``, ``promo``, ``prize_short``, ``stage_title`` y ``days_left``.

Cierre: el payload **no publica fecha absoluta**, sólo ``days_left`` relativo.
Ese valor es dato explícito de la fuente (no prosa), así que se deriva
``close_date = hoy + days_left`` al momento de la captura y el candidato lleva
el topic ``close-date-derived``. Si ``days_left`` falta o no es un entero, sale
``close_date=None`` + marca ``close-date-unknown``. La fecha real de la ficha
sigue siendo la fuente preferida; la derivada es una aproximación declarada, no
un invento silencioso.

Política: ``robots.txt`` (205 bytes, ``200 text/plain``) sólo prohíbe patrones de
afiliados y de ordenación (``.*affiliate-links.*``, ``.*?order_.*``,
``.*/message/.*``, ``.*/protected/.*``), con ``Crawl-delay: 1``;
``/async/api-internals/public/challenge/search`` y ``/<slug>`` no están
cubiertos. 2 peticiones por corrida diaria.

Anti-bot: el sitio monta AWS WAF (``waf-config``, ``awswaf.com``). El detector
es estructural — marcador **y** cero resultados — así que la página de challenge
devuelve ``[]`` en vez de candidatos basura.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, time, timedelta
from urllib.parse import urlparse

import structlog

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import clean_text, fetch_httpx_text, thin_fill_candidates
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "herox"
BASE_URL = "https://www.herox.com/"
ENDPOINT = "https://www.herox.com/async/api-internals/public/challenge/search"
ENTITY = "HeroX"
COUNTRY = "International"
ALLOWED_DOMAINS = ("herox.com", "www.herox.com")
CATEGORIES = ["innovation", "challenges", "prizes"]

# Medido: `stage=enter` deja sólo los retos con envío abierto (53 de 682).
OPEN_STAGE = "enter"
PAGE_SIZE = 50  # el endpoint recorta page_size a 50
MAX_PAGES = 2
MAX_CANDIDATES = 60
ORDER = "popularity"

# Rutas del sitio que no son fichas de reto (se descartan por path).
NAV_PATHS = {
    "/about",
    "/blog",
    "/cookie-policy",
    "/crowdsourcing-projects",
    "/events",
    "/faq",
    "/help",
    "/how-it-works",
    "/i-want-to-launch-challenge",
    "/partners",
    "/partnerships",
    "/press-kit",
    "/privacy-policy",
    "/results",
    "/sign-in",
    "/sign-up",
    "/terms-of-use",
}

CHALLENGE_MARKERS = (
    "waf-config",
    "awswaf",
    "aws waf",
    "just a moment",
    "attention required",
    "cf-browser-verification",
    "challenge-platform",
    "captcha-delivery",
    "request unsuccessful",
)

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = "(close date unknown — verify on the challenge page)"


def search_url(page: int, base_url: str | None = None) -> str:
    root = (base_url or BASE_URL).rstrip("/")
    return (
        f"{root}/async/api-internals/public/challenge/search"
        f"?page={page}&page_size={PAGE_SIZE}&order={ORDER}&stage={OPEN_STAGE}"
    )


def is_detail_url(url: str) -> bool:
    """True when *url* is a HeroX challenge page (``/<slug>``), not site chrome."""
    parsed = urlparse(url or "")
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    path = parsed.path.rstrip("/") or "/"
    if path == "/" or path.lower() in NAV_PATHS:
        return False
    return path.count("/") == 1


def count_results(content: str) -> int:
    """Number of challenge items in a payload (0 for a WAF page)."""
    try:
        data = json.loads(content or "")
    except (ValueError, TypeError):
        return 0
    items = data.get("results") if isinstance(data, dict) else None
    return len(items) if isinstance(items, list) else 0


def _as_int(value: object) -> int:
    """Best-effort int for JSON counters (0 on garbage)."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return 0


def is_challenge_page(content: str) -> bool:
    """True when *content* is a WAF challenge, not the challenge search JSON."""
    text = content or ""
    lowered = text.lower()
    if not any(marker in lowered for marker in CHALLENGE_MARKERS):
        return False
    return count_results(text) == 0


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    if "close date unknown" not in (candidate.summary or "").lower():
        candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}".strip()
    return candidate


def parse_item(item: dict) -> OpportunityCandidate | None:
    """Candidate for one ``results[]`` item, or ``None`` when it is not a call."""
    if not isinstance(item, dict):
        return None
    title = clean_text(item.get("title"))
    url = clean_text(item.get("url"))
    if not title or not is_detail_url(url):
        return None
    stage = clean_text(item.get("stage_title"))
    if stage and stage.lower() not in {"enter", "pre registration", "submission deadline"}:
        return None
    creator = clean_text(item.get("creator_title"))
    promo = clean_text(item.get("promo"))
    prize = clean_text(item.get("prize_short"))
    days_left = item.get("days_left")
    derived_days = (
        days_left
        if isinstance(days_left, int) and not isinstance(days_left, bool) and days_left >= 0
        else None
    )
    close_date = None
    if derived_days is not None:
        close_date = datetime.combine(
            datetime.now(UTC).date() + timedelta(days=derived_days), time.min
        )
    summary_parts = [
        part
        for part in (
            f"Prize: {prize}" if prize else "",
            f"{days_left} days left (per site)" if isinstance(days_left, int) else "",
            f"Stage: {stage}" if stage else "",
            promo,
        )
        if part
    ]
    candidate = OpportunityCandidate(
        title=title[:200],
        entity=creator or ENTITY,
        country=COUNTRY,
        official_url=url.split("?")[0],
        language="en",
        summary=" — ".join(summary_parts)[:700] or title,
        categories=list(CATEGORIES),
        topics=[SOURCE_KEY],
        raw_text=" — ".join(part for part in (title, creator, promo, prize) if part)[:2500],
        confidence_score=0.7,
        funding_amount_raw=prize or None,
        external_id=str(item.get("id") or urlparse(url).path.strip("/")),
        close_date=close_date,
    )
    if close_date is None:
        return mark_close_unknown(candidate)
    candidate.topics = [*candidate.topics, "close-date-derived"]
    return candidate


@register(SOURCE_KEY)
class HeroxConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        """Fetch every open-challenge page and merge them into one payload."""
        merged: list[object] = []
        total = 0
        pages = 0
        for page in range(1, MAX_PAGES + 1):
            final_url, content, _ = await fetch_httpx_text(
                search_url(page, self.base_url),
                headers={"Accept": "application/json"},
                fallback_content_type="application/json",
                timeout_seconds=30,
                retries=1,
                playwright_fallback=False,
            )
            if is_challenge_page(content):
                logger.warning("herox_challenge_page", url=final_url)
                continue
            try:
                data = json.loads(content)
            except (ValueError, TypeError):
                logger.warning("herox_invalid_json", url=final_url)
                continue
            items = data.get("results") if isinstance(data, dict) else None
            if not isinstance(items, list) or not items:
                continue
            pages += 1
            total = _as_int(data.get("count")) or total
            merged.extend(items)
        payload = json.dumps({"count": total, "results": merged})
        return RawSourceResult(
            source_key=self.source_key,
            url=search_url(1, self.base_url),
            content=payload,
            content_type="application/json",
            metadata={"pages": pages, "count": total},
        )

    def parse_payload(self, payload: str) -> list[OpportunityCandidate]:
        """Parse sincrónico y testeable del JSON de búsqueda (sin red)."""
        if is_challenge_page(payload):
            logger.warning("herox_challenge_page", url=ENDPOINT)
            return []
        try:
            data = json.loads(payload)
        except (ValueError, TypeError):
            logger.warning("herox_invalid_json", url=ENDPOINT)
            return []
        items = data.get("results") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return []
        candidates: list[OpportunityCandidate] = []
        seen: set[str] = set()
        for item in items:
            candidate = parse_item(item)
            if candidate is None or candidate.official_url in seen:
                continue
            seen.add(candidate.official_url)
            candidates.append(candidate)
            if len(candidates) >= MAX_CANDIDATES:
                break
        return thin_fill_candidates(candidates)

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_payload(raw.content)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not a HeroX challenge page")
        return ValidationResult(ok=True)
