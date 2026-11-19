"""MIT Solve challenges connector — listado Livewire (JSON propio del mismo host).

Fuente: ``https://solve.mit.edu/challenges``. El HTML servido (189.575 bytes,
``200``) **no trae las tarjetas**: el listado vive en dos componentes Livewire 3
(``challenges.open-challenges`` y ``challenges.past-challenges``) que se cargan
en el cliente con ``x-intersect="$wire.__lazyLoad('<payload base64>')"``. La
captura con navegador real detrás de mitmproxy (carril B del runbook) mostró el
contrato, que es del **mismo host** y reproducible sin navegador:

1. ``GET /challenges`` → cookies ``XSRF-TOKEN`` y ``mit_solve_session``, y en el
   HTML los atributos ``wire:snapshot`` (JSON del componente, con ``memo.name``)
   y ``x-intersect`` (payload base64 de la llamada ``__lazyLoad``).
2. ``POST /livewire/update`` con ``X-XSRF-TOKEN`` (cookie, URL-decoded) y el
   cuerpo ``{"_token", "components":[{"snapshot", "updates", "calls"}]}``.

Medido en vivo (2026-11-17): el POST devuelve ``200 application/json`` 26.282
bytes con ``components[0].effects.html`` = el HTML ya renderizado de las 3
tarjetas abiertas. Sin ``X-XSRF-TOKEN`` la misma llamada devuelve ``419 Page
Expired``, así que el token es obligatorio (no hay endpoint público de datos:
``/api/challenges`` y ``/livewire/update`` en GET devuelven ``404``).

Estructura de tarjeta (medida):

    <div wire:key="challenge-…">
      <h3 class="mb-4 heading-5">Future Health Impact Challenge</h3>
      <p><span class="font-bold">Status:</span> Coming Soon</p>
      <div x-tooltip.raw="Applications Open - December 1, 2026" …></div>
      <div x-tooltip.raw="Solution Deadline - December 2, 2026" …></div>
      <a href="https://solve.mit.edu/challenges/<slug>" title="…"></a>

Fecha de cierre: el tooltip ``Solution Deadline - <fecha>``, parseado con el
helper compartido (que ya entiende la etiqueta ``deadline``). Si la tarjeta no
trae ese hitito, ``close_date=None`` + marca ``close-date-unknown``: nunca se
inventa una fecha a partir de "Closing Soon".

Política: ``robots.txt`` (24 bytes) dice ``User-agent: * / Disallow:`` — nada
prohibido, y el ``sitemap.xml`` (3,4 MB, 115 fichas de reto) confirma que el
sitio publica sus fichas. 2 peticiones por corrida diaria, sin login ni datos
personales.

Anti-bot: detector estructural (marcador de WAF **y** cero enlaces de reto).
"""

from __future__ import annotations

import html as html_module
import json
import re
from datetime import datetime
from http.cookiejar import Cookie
from urllib.parse import unquote, urlparse

import structlog
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import (
    BROWSER_UA,
    clean_text,
    extract_close_date,
    fetch_httpx_text,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "mit-solve"
BASE_URL = "https://solve.mit.edu/challenges"
UPDATE_URL = "https://solve.mit.edu/livewire/update"
ENTITY = "MIT Solve"
COUNTRY = "International"
ALLOWED_DOMAINS = ("solve.mit.edu",)
CATEGORIES = ["innovation", "challenges", "social-impact"]

OPEN_COMPONENT = "challenges.open-challenges"
DETAIL_PREFIX = "https://solve.mit.edu/challenges/"
# Rutas del sitio que cuelgan del prefijo del listado.
LISTING_PATHS = {
    "/challenges",
    "/challenges/",
    "/challenges/index",
    "/challenges/faq",
}

CHALLENGE_MARKERS = (
    "just a moment",
    "attention required",
    "cf-browser-verification",
    "challenge-platform",
    "captcha-delivery",
    "request unsuccessful",
    "_incapsula_resource",
)

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = "(close date unknown — verify on the challenge page)"

# El componente se declara en un único div con los dos atributos que necesitamos.
_COMPONENT_RE = re.compile(
    r'<div[^>]*wire:snapshot="(?P<snapshot>[^"]*)"'
    r'[^>]*x-intersect="\$wire\.__lazyLoad\('
    r"(?:&#0?39;|')(?P<payload>[^&']*)(?:&#0?39;|')\)\"",
    re.DOTALL,
)


# Cookie HTTP de `http.cookiejar`: el módulo no tiene tipo público estable.
NO_DOMAIN_MATCH = 1 << 20


def _domain_match_rank(domain: str, host: str) -> int:
    """Cuán específico es ``domain`` para ``host``. Menor es mejor.

    ``solve.mit.edu`` (rank 0) le gana a ``.mit.edu``. Un dominio que no cubre
    ``host`` recibe :data:`NO_DOMAIN_MATCH`, así nunca desplaza a uno que sí.
    """
    normalized = (domain or "").strip().lower().lstrip(".")
    if not normalized or not host:
        return NO_DOMAIN_MATCH
    if normalized == host:
        return 0
    if host.endswith("." + normalized):
        # Cuanto más largo el sufijo, más específico (menor el rank).
        return len(host) - len(normalized)
    return NO_DOMAIN_MATCH


def _xsrf_cookie_rank(cookie: Cookie, host: str) -> tuple[int, int, str, str, str]:
    """Clave de orden total: nunca decide el orden de iteración del jar."""
    return (
        _domain_match_rank(cookie.domain, host),
        # `/` primero: es el path con el que Laravel emite `XSRF-TOKEN`.
        0 if (cookie.path or "/") == "/" else 1,
        (cookie.domain or "").lower(),
        cookie.path or "/",
        cookie.value or "",
    )


def is_detail_url(url: str) -> bool:
    parsed = urlparse(url or "")
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    if not parsed.path.startswith("/challenges/"):
        return False
    return parsed.path not in LISTING_PATHS


def count_cards(content: str) -> int:
    """Number of challenge cards in a listing fragment (0 for an empty shell)."""
    if not (content or "").strip():
        return 0
    tree = HTMLParser(content)
    return sum(
        1 for anchor in tree.css("a[href]") if is_detail_url(anchor.attributes.get("href") or "")
    )


def is_challenge_page(content: str) -> bool:
    """True when *content* is an anti-bot shell, not the challenge listing."""
    text = content or ""
    lowered = text.lower()
    if not any(marker in lowered for marker in CHALLENGE_MARKERS):
        return False
    return count_cards(text) == 0


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    if "close date unknown" not in (candidate.summary or "").lower():
        candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}".strip()
    return candidate


def extract_livewire_component(html: str) -> tuple[str, str] | None:
    """``(snapshot_json, lazy_payload)`` del componente de retos abiertos.

    El HTML declara dos componentes (abiertos y pasados); se elige el que se
    llama ``challenges.open-challenges`` por su ``memo.name``, no por orden.
    """
    for match in _COMPONENT_RE.finditer(html or ""):
        raw_snapshot = html_module.unescape(match.group("snapshot"))
        try:
            snapshot = json.loads(raw_snapshot)
        except (ValueError, TypeError):
            continue
        name = ((snapshot.get("memo") or {}) if isinstance(snapshot, dict) else {}).get("name")
        if name == OPEN_COMPONENT:
            return raw_snapshot, match.group("payload")
    return None


def build_update_body(snapshot: str, payload: str) -> dict:
    """Cuerpo exacto que espera Livewire para ``__lazyLoad`` (medido).

    Sin ``_token``: Laravel resuelve el CSRF con el header ``X-XSRF-TOKEN`` del
    request, y mandar además el valor cifrado de la cookie como ``_token``
    devuelve ``419 Page Expired`` (medido 2026-11-17).
    """
    return {
        "components": [
            {
                "snapshot": snapshot,
                "updates": {},
                "calls": [{"path": "", "method": "__lazyLoad", "params": [payload]}],
            }
        ],
    }


def parse_deadline(card) -> tuple[datetime | None, datetime | None]:
    """``(open_date, close_date)`` desde los tooltips de la tarjeta."""
    open_date: datetime | None = None
    close_date: datetime | None = None
    for node in card.css("[x-tooltip\\.raw]"):
        raw = html_module.unescape(node.attributes.get("x-tooltip.raw") or "")
        if not raw:
            continue
        lowered = raw.lower()
        if "deadline" in lowered and close_date is None:
            close_date = extract_close_date(raw)
        elif "applications open" in lowered and open_date is None:
            open_date = extract_close_date(raw.replace("Applications Open", "Deadline"))
    return open_date, close_date


def parse_card(card) -> OpportunityCandidate | None:
    """Candidate for one rendered challenge card, or ``None`` when it is noise."""
    anchor = None
    for candidate_anchor in card.css("a[href]"):
        if is_detail_url(candidate_anchor.attributes.get("href") or ""):
            anchor = candidate_anchor
            break
    if anchor is None:
        return None
    url = (anchor.attributes.get("href") or "").split("?")[0].split("#")[0]
    title_node = card.css_first("h3")
    title = clean_text(anchor.attributes.get("title")) or (
        clean_text(title_node.text()) if title_node is not None else ""
    )
    if not title:
        return None
    text = clean_text(card.text())
    open_date, close_date = parse_deadline(card)
    candidate = OpportunityCandidate(
        title=title[:200],
        entity=ENTITY,
        country=COUNTRY,
        official_url=url,
        language="en",
        summary=text[:700] or title,
        categories=list(CATEGORIES),
        topics=[SOURCE_KEY],
        raw_text=text[:2500] or title,
        confidence_score=0.75,
        open_date=open_date,
        close_date=close_date,
        external_id=urlparse(url).path.rstrip("/").rsplit("/", 1)[-1],
    )
    if close_date is None:
        candidate = mark_close_unknown(candidate)
    return candidate


@register(SOURCE_KEY)
class MitSolveConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        """GET el listado, resolver el contrato Livewire y pedir el fragmento."""
        listing_url = self.base_url
        final_url, listing_html, _ = await fetch_httpx_text(
            listing_url,
            fallback_content_type="text/html",
            timeout_seconds=30,
            retries=1,
            playwright_fallback=False,
        )
        if is_challenge_page(listing_html):
            logger.warning("mit_solve_challenge_page", url=final_url)
            return RawSourceResult(
                source_key=self.source_key,
                url=final_url,
                content=listing_html,
                content_type="text/html",
            )
        component = extract_livewire_component(listing_html)
        if component is None:
            logger.warning("mit_solve_no_livewire_component", url=final_url)
            return RawSourceResult(
                source_key=self.source_key,
                url=final_url,
                content=listing_html,
                content_type="text/html",
            )
        snapshot, payload = component
        token = await self._csrf_token()
        if not token:
            logger.warning("mit_solve_no_csrf_token", url=final_url)
            return RawSourceResult(
                source_key=self.source_key,
                url=final_url,
                content=listing_html,
                content_type="text/html",
            )
        body = build_update_body(snapshot, payload)
        _, response_text, content_type = await fetch_httpx_text(
            UPDATE_URL,
            method="POST",
            payload=body,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "X-Livewire": "1",
                "X-XSRF-TOKEN": token,
                "Referer": final_url,
                "User-Agent": BROWSER_UA,
            },
            fallback_content_type="application/json",
            timeout_seconds=30,
            retries=1,
            playwright_fallback=False,
        )
        fragment = extract_livewire_html(response_text)
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=fragment if fragment is not None else response_text,
            content_type="text/html",
            metadata={"transport": "livewire-update"},
        )

    async def _csrf_token(self) -> str:
        """``XSRF-TOKEN`` que dejó el GET del listado en el cliente compartido."""
        from app.core.http_client import http_client

        try:
            client = await http_client()
        except Exception as exc:  # noqa: BLE001
            logger.warning("mit_solve_client_unavailable", error=str(exc))
            return ""
        # El sitio setea `XSRF-TOKEN` en más de un dominio/path, y
        # `cookies.get` lanza CookieConflict cuando hay duplicados. Se elige por
        # relevancia para el host de la request: el orden del jar de
        # `http.cookiejar` es el de inserción por dominio/path, **no** recencia,
        # así que elegir por posición manda el token de otro dominio y Laravel
        # contesta `419 Page Expired` en silencio.
        matches = [c for c in client.cookies.jar if c.name == "XSRF-TOKEN"]
        if not matches:
            return ""
        host = (urlparse(UPDATE_URL).hostname or "").lower()
        best = min(matches, key=lambda c: _xsrf_cookie_rank(c, host))
        if _domain_match_rank(best.domain, host) == NO_DOMAIN_MATCH:
            # Ningún token cubre este host: mejor fallar ruidoso (el caller
            # loguea `mit_solve_no_csrf_token`) que mandar uno ajeno.
            return ""
        return unquote(best.value or "")

    def parse_html(self, html: str, page_url: str = BASE_URL) -> list[OpportunityCandidate]:
        """Parse sincrónico y testeable del fragmento renderizado (sin red)."""
        if is_challenge_page(html):
            logger.warning("mit_solve_challenge_page", url=page_url)
            return []
        tree = HTMLParser(html)
        candidates: list[OpportunityCandidate] = []
        seen: set[str] = set()
        for card in tree.css("div[wire\\:key]"):
            candidate = parse_card(card)
            if candidate is None or candidate.official_url in seen:
                continue
            seen.add(candidate.official_url)
            candidates.append(candidate)
        return thin_fill_candidates(candidates)

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_html(raw.content, raw.url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not an MIT Solve challenge page")
        return ValidationResult(ok=True)


def extract_livewire_html(payload: str) -> str | None:
    """HTML renderizado dentro de la respuesta de ``/livewire/update``."""
    try:
        data = json.loads(payload or "")
    except (ValueError, TypeError):
        return None
    components = data.get("components") if isinstance(data, dict) else None
    if not isinstance(components, list) or not components:
        return None
    effects = components[0].get("effects") if isinstance(components[0], dict) else None
    if not isinstance(effects, dict):
        return None
    html = effects.get("html")
    return html if isinstance(html, str) else None
