"""VC4A Programs (África) connector — listado WordPress servido por el servidor.

Fuente: ``https://vc4a.com/programs/``. Aunque VC4A es una plataforma, su
listado **sí** es HTML servido (WordPress + tema propio): ``GET /programs/``
responde ``200 text/html`` 69.753 bytes en 0,9 s con 9 tarjetas en dos bloques
(destacado y resto) y ``GET /programs/page/2/`` otras 5 tarjetas. Contrato
verificado en vivo (2026-11-17); no hace falta navegador ni endpoint oculto.

Estructura de cada tarjeta (medida):

    <li class="opportunity-info-card …">
      <a class="opportunity-info-card__pre-heading" href="/<org>/">Org</a>
      <h4 class="opportunity-info-card__title">
        <a class="hidden-link" href="/<org>/<programa>/">Título</a></h4>
      <div class="opportunity-info-card__tagline">Lema</div>
      <span class="tag__name">Acceleration Program</span>
      <time datetime="2026-11-20T23:59:00+00:00">Applications close Nov. 20</time>

Cierre: el atributo ``datetime`` del ``<time>`` (con hora y tz), pasado por el
helper compartido. Si un programa no publica fecha, ``close_date=None`` + marca
``close-date-unknown``: nunca se inventa.

Política: ``robots.txt`` (200 text/plain, 147 bytes) sólo prohíbe
``//wp-admin/`` (y bloquea a SemrushBot/AhrefsBot); ``/programs/`` y su
paginación no están cubiertos. Los términos del sitio prohíben el descargado
automatizado *«except for Internet search engines … and non-commercial public
archives … that comply with our robots.txt file, or “well-behaved” web
services/RSS/Atom clients»*. Este conector es exactamente el caso permitido:
1 corrida diaria, 2 peticiones, sin login, sin datos personales y respetando
``robots.txt``. Caveat honesto: el dueño se reserva definir "well-behaved", así
que la fuente queda habilitada con esta nota y se apaga si VC4A lo pide.

Anti-bot: detector estructural (marcador de WAF **y** cero tarjetas), nunca por
marcador solo — lección de L4.
"""

from __future__ import annotations

from urllib.parse import urlparse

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

SOURCE_KEY = "vc4a-programs"
BASE_URL = "https://vc4a.com/programs/"
ENTITY = "VC4A"
COUNTRY = "International"
ALLOWED_DOMAINS = ("vc4a.com", "www.vc4a.com")
CATEGORIES = ["acceleration", "funding", "africa"]

# El listado completo son 2 páginas (9 + 5 tarjetas medidas). El techo deja
# margen si VC4A crece sin disparar el presupuesto de dominio (L6).
PAGE_SIZE = 9
MAX_PAGES = 2
MAX_CANDIDATES = 40

LIST_PATH = "/programs"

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
UNKNOWN_CLOSE_NOTE = "(close date unknown — verify on the organiser's page)"


def programs_page_url(page: int) -> str:
    """URL of one listing page (page 1 is the bare listing URL, as the site does)."""
    return BASE_URL if page <= 1 else f"{BASE_URL}page/{page}/"


def is_allowed_host(url: str) -> bool:
    return (urlparse(url or "").hostname or "").lower() in ALLOWED_DOMAINS


def is_detail_url(url: str) -> bool:
    """True when *url* is a program page, not the listing or a site section.

    Las fichas cuelgan de un path de dos segmentos (``/<organización>/<programa>/``);
    el listado y sus secciones (``/programs/``, ``/events/``, ``/blog/``) no.
    """
    parsed = urlparse(url or "")
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    segments = [part for part in parsed.path.split("/") if part]
    return len(segments) >= 2


def count_cards(content: str) -> int:
    """Number of program cards in a listing fragment (0 for a challenge page)."""
    if not (content or "").strip():
        return 0
    return len(HTMLParser(content).css("li.opportunity-info-card"))


def is_challenge_page(content: str) -> bool:
    """True when *content* is an anti-bot shell, not the opportunity listing.

    Structural on purpose: a WAF marker alone proves nothing (the script is
    injected into good pages too — measured on CAF, L4). The challenge is the
    response that carries the marker **and** no program card.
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


def _node_text(node) -> str:
    return clean_text(node.text()) if node is not None else ""


def parse_card(card) -> OpportunityCandidate | None:
    """Candidate for one ``li.opportunity-info-card`` node, or ``None``."""
    title_anchor = card.css_first(".opportunity-info-card__title a")
    if title_anchor is None:
        title_anchor = card.css_first("a.hidden-link")
    title = _node_text(title_anchor)
    href = clean_text(title_anchor.attributes.get("href")) if title_anchor is not None else ""
    if not title or not href:
        return None
    url = href.split("#")[0]
    if not is_detail_url(url):
        return None

    organiser = _node_text(card.css_first(".opportunity-info-card__pre-heading"))
    tagline = _node_text(card.css_first(".opportunity-info-card__tagline"))
    kind = _node_text(card.css_first(".tag__name"))
    time_node = card.css_first("time")
    close_date = extract_close_date(
        clean_text(time_node.attributes.get("datetime")) if time_node is not None else ""
    )

    summary_parts = [part for part in (tagline, kind, organiser) if part]
    candidate = OpportunityCandidate(
        title=title[:200],
        entity=organiser or ENTITY,
        country=COUNTRY,
        official_url=url,
        language="en",
        summary=" — ".join(summary_parts)[:700] or title,
        categories=list(CATEGORIES) + ([kind] if kind else []),
        topics=[SOURCE_KEY],
        raw_text=" — ".join(part for part in (title, tagline, kind, organiser) if part)[:2500],
        confidence_score=0.75,
        close_date=close_date,
        external_id=urlparse(url).path.rstrip("/").rsplit("/", 1)[-1],
    )
    if close_date is None:
        candidate = mark_close_unknown(candidate)
    return candidate


@register(SOURCE_KEY)
class Vc4aProgramsConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL
    LIST_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        pages: list[str] = []
        for page in range(1, MAX_PAGES + 1):
            try:
                _, content, _ = await fetch_httpx_text(
                    programs_page_url(page),
                    fallback_content_type="text/html",
                    timeout_seconds=30,
                    retries=1,
                    playwright_fallback=False,
                )
            except Exception as exc:  # red caída: se conserva lo ya obtenido
                logger.warning("vc4a_fetch_failed", page=page, error=str(exc))
                break
            if is_challenge_page(content):
                logger.warning("vc4a_challenge_page", page=page)
                break
            cards = count_cards(content)
            if cards == 0:
                logger.warning("vc4a_empty_page", page=page)
                break
            pages.append(content)
            if cards < PAGE_SIZE:
                break
        content = "\n".join(pages)
        if not content:
            logger.warning("vc4a_no_pages", url=self.base_url)
        return RawSourceResult(
            source_key=self.source_key,
            url=self.base_url,
            content=content,
            content_type="text/html",
            metadata={"pages": len(pages), "list_url": BASE_URL},
        )

    def parse_html(self, html: str, page_url: str) -> list[OpportunityCandidate]:
        """Parse sincrónico y testeable del listado (sin red)."""
        if is_challenge_page(html):
            logger.warning("vc4a_challenge_in_parse", url=page_url)
            return []
        tree = HTMLParser(html or "")
        candidates: list[OpportunityCandidate] = []
        seen: set[str] = set()
        for card in tree.css("li.opportunity-info-card"):
            candidate = parse_card(card)
            if candidate is None or candidate.official_url in seen:
                continue
            seen.add(candidate.official_url)
            candidates.append(candidate)
            if len(candidates) >= MAX_CANDIDATES:
                break
        if not candidates:
            logger.warning("vc4a_no_candidates", url=page_url)
        return thin_fill_candidates(candidates)

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_html(raw.content, raw.url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(
                ok=False, reason="URL is not a VC4A program page (/<org>/<program>/)"
            )
        return ValidationResult(ok=True)
