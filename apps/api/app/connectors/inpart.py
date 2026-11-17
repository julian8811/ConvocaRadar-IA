"""in-part Connect campaigns connector — listado SSR de campañas de scouting.

Fuente: ``https://www.inpart.io/network/campaigns``. Medido en vivo (2026-11-17):
``GET`` responde ``200 text/html`` 318.617 bytes en 0,94 s y el HTML **ya trae
las tarjetas** (SvelteKit renderiza en servidor), así que no hace falta ni
navegador ni endpoint oculto: carril A del runbook.

Estructura real de cada tarjeta (medida):

    <li class="justify-self-center">
      <div class="max-w-sm …">
        …
        <span class="text-xs … text-primary-500">Closing on Nov 23, 2026</span>
        <h3 class="mt-2 mb-6 text-xl font-medium leading-tight">
          <a href="/network/campaigns/WYxk8mepXXeMyJNj">Seeking Chemical Masking
          Platforms for Next-generation Conditionally Active Biologics</a></h3>
        …
        <span class="… text-gray-dark-600">6 days left</span>

Sólo hay 4 campañas públicas en el listado (no hay paginación). El cierre se
lee con ``extract_close_date`` sobre el texto de la tarjeta (``Closing on Nov
23, 2026`` → 2026-11-23). Si una campaña no publica fecha, el candidato sale con
``close_date=None`` y la marca ``close-date-unknown``: nunca se inventa.

Política: ``robots.txt`` (546 bytes, ``200 text/plain``) sólo prohíbe
``/admin``; ``/network/campaigns`` no está cubierto. Sin login, sin datos
personales, 1 petición por corrida diaria.

Anti-bot: detector estructural (marcador de WAF **y** cero enlaces de detalle),
nunca por marcador solo — lección de L4.
"""

from __future__ import annotations

import re
from urllib.parse import urljoin, urlparse

import structlog
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import (
    clean_text,
    extract_close_date,
    fetch_httpx_text,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "inpart-campaigns"
BASE_URL = "https://www.inpart.io/network/campaigns"
ENTITY = "in-part (Connect)"
COUNTRY = "International"
ALLOWED_DOMAINS = ("inpart.io", "www.inpart.io")
CATEGORIES = ["innovation", "open-innovation", "technology-scouting"]

# Ficha de campaña: ``/network/campaigns/<id>`` (id opaco de 16 caracteres).
# El listado (``/network/campaigns``), sus anclas (``#campaigns``) y las rutas
# hermanas (``/network``, ``/products/connect/campaigns/tips``) no matchean.
DETAIL_PATH_RE = re.compile(r"^/network/campaigns/[A-Za-z0-9]+/?$")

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
UNKNOWN_CLOSE_NOTE = "(close date unknown — verify on the campaign page)"

MAX_CANDIDATES = 60


def is_detail_url(url: str) -> bool:
    """True when *url* is an in-part campaign detail page (own host, own path)."""
    parsed = urlparse(url or "")
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return bool(DETAIL_PATH_RE.match(parsed.path))


def campaign_id(url: str) -> str:
    return urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]


def count_cards(content: str) -> int:
    """Number of campaign detail links in a listing fragment (0 for a shell)."""
    if not (content or "").strip():
        return 0
    tree = HTMLParser(content)
    return len(tree.css('a[href*="/network/campaigns/"]'))


def is_challenge_page(content: str) -> bool:
    """True when *content* is an anti-bot shell, not the campaign listing.

    Structural on purpose: un marcador de WAF solo no prueba nada (el script se
    inyecta también en la página buena — medido en CAF, L4). El challenge es la
    respuesta que trae el marcador **y** cero enlaces de campaña.
    """
    text = content or ""
    lowered = text.lower()
    if not any(marker in lowered for marker in CHALLENGE_MARKERS):
        return False
    return count_cards(text) == 0


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Marca explícita de cierre desconocido (sin fecha no hay apertura)."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    if "close date unknown" not in (candidate.summary or "").lower():
        candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}".strip()
    return candidate


def _card_node(anchor):
    """Ancestro ``li`` de la tarjeta (ahí vive el texto con el cierre)."""
    node = anchor
    for _ in range(6):
        node = node.parent
        if node is None:
            return None
        if (getattr(node, "tag", "") or "").lower() == "li":
            return node
    return None


def _node_text(node) -> str:
    return clean_text(node.text()) if node is not None else ""


def parse_card(anchor, page_url: str) -> OpportunityCandidate | None:
    """Candidate for one campaign anchor, or ``None`` when it is noise."""
    href = clean_text(anchor.attributes.get("href"))
    if not href or href.startswith(("#", "mailto:", "javascript:")):
        return None
    url = urljoin(page_url, href)
    if not is_detail_url(url):
        return None
    title = _node_text(anchor)
    if len(title) < 8:
        # El ancla de la imagen y los "Submit now" no llevan título útil.
        return None
    card = _card_node(anchor)
    text = _node_text(card) or title
    close_date = extract_close_date(text)
    official_url = f"https://www.inpart.io/network/campaigns/{campaign_id(url)}"
    candidate = OpportunityCandidate(
        title=title[:200],
        entity=ENTITY,
        country=COUNTRY,
        official_url=official_url,
        language="en",
        summary=text[:700] or title,
        categories=list(CATEGORIES),
        topics=[SOURCE_KEY],
        raw_text=text[:2500] or title,
        confidence_score=0.7,
        close_date=close_date,
        external_id=campaign_id(official_url),
    )
    if close_date is None:
        candidate = mark_close_unknown(candidate)
    return candidate


@register(SOURCE_KEY)
class InpartCampaignsConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        final_url, content, content_type = await fetch_httpx_text(
            self.base_url,
            fallback_content_type="text/html",
            timeout_seconds=30,
            retries=1,
            playwright_fallback=False,
        )
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=content,
            content_type=content_type,
        )

    def parse_html(self, html: str, page_url: str) -> list[OpportunityCandidate]:
        """Parse sincrónico y testeable del listado (sin red)."""
        if is_challenge_page(html):
            logger.warning("inpart_campaigns_challenge_page", url=page_url)
            return []
        tree = HTMLParser(html)
        candidates: list[OpportunityCandidate] = []
        seen: set[str] = set()
        for anchor in tree.css("a[href]"):
            candidate = parse_card(anchor, page_url)
            if candidate is None or candidate.official_url in seen:
                continue
            seen.add(candidate.official_url)
            candidates.append(candidate)
            if len(candidates) >= MAX_CANDIDATES:
                break
        return thin_fill_candidates(candidates)

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_html(raw.content, raw.url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not an in-part campaign page")
        return ValidationResult(ok=True)
