"""ONU Turismo (UN Tourism) startup competitions connector.

Fuente: ``https://www.untourism.int/es/onu-turismo-competiciones-startup`` —
listado HTML servido por Drupal 10 (sin navegador: 174.206 bytes medidos
2026-11-17). La página agrupa las competiciones por año con un encabezado
``h2`` ("Retos y competiciones 2026", "… 2025", …) y, debajo, una tarjeta
``div.paragraph--paragraph-cards`` por competición::

    <div class="paragraph paragraph--paragraph-cards …">
      <img …>                                     (imagen, se ignora)
      <div class="p--content">
        <h5 class="field field--field-title h5">Ukrainian Chapter</h5>
        <div class="field field--field-paragraph-text …">Descripción…</div>
        <a href="/es/node/17119">More info</a>
      </div>
    </div>

Reglas de parseo:
- Sólo cuenta el bloque del año **más nuevo** (el vigente). Los bloques
  anteriores son el archivo histórico de ediciones ya cerradas: emitirlos
  llenaría el catálogo de convocatorias muertas. El año se lee del encabezado
  en el orden del documento, no de una lista fija.
- El enlace "More info" apunta a dos formas reales: ficha propia
  (``/es/node/<id>``, ``/es/onu-turismo-competiciones-startup/<slug>``) o
  página de socio (``https://tourismstartups.org``). Sólo se emiten las fichas
  dentro de ``untourism.int``; los enlaces externos se descartan (no son
  verificables con ``allowed_domains``).
- El listado **no publica fechas de cierre**: todos los candidatos salen con
  ``close_date=None`` y la marca explícita ``close-date-unknown``. Nunca se
  inventa una fecha ni se declara "abierta".

Política: ``robots.txt`` es legible (200 text/plain) y su bloque ``User-agent:
*`` es el endurecido de Drupal: prohíbe ``/core/`` parcialmente, ``/user/``,
  ``/sites/default/files/{tmp,private,php,translations}``, ``/webform/*/results``,
  ``/taxonomy/term/*/edit`` y ``/update.php``. Ni el path del listado
  (``/es/onu-turismo-competiciones-startup``) ni las fichas (``/es/node/<id>``)
  quedan cubiertos. No hay login. Sin navegador: HTTP plano alcanza.
"""

from __future__ import annotations

import re
from urllib.parse import urljoin, urlparse

import structlog
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import clean_text, fetch_httpx_text, thin_fill_candidates
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "untourism-startups"
BASE_URL = "https://www.untourism.int/es/onu-turismo-competiciones-startup"
ENTITY = "ONU Turismo / UN Tourism"
COUNTRY = "International"
ALLOWED_DOMAINS = ("untourism.int", "www.untourism.int")
CATEGORIES = ["turismo", "startups", "innovacion", "competiciones"]

# Fichas propias de competición dentro del dominio.
DETAIL_PATH_RE = re.compile(
    r"^/es/(?:node/\d+|onu-turismo-competiciones-startup/[^/]+|retos-y-competiciones/[^/]+)/?$",
    re.IGNORECASE,
)
# Encabezado de bloque anual: "Retos y competiciones 2026".
YEAR_HEADING_RE = re.compile(r"competicion\w*\s+(\d{4})", re.IGNORECASE)

CARD_SELECTOR = "div.paragraph--paragraph-cards"
CARD_TITLE_SELECTOR = "h5.field--field-title"
CARD_TEXT_SELECTOR = "div.field--field-paragraph-text"

MAX_CANDIDATES = 40

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown — verificar vigencia en la página oficial]"
)


def is_detail_url(url: str) -> bool:
    """True when *url* is a UN Tourism competition ficha (not an external partner)."""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        return False
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return bool(DETAIL_PATH_RE.match(parsed.path))


def _node_text(node) -> str:
    return clean_text(node.text()) if node is not None else ""


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Marca explícita de cierre desconocido (sin fecha no hay apertura)."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    if "desconocido" not in (candidate.summary or "").lower():
        candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


def sections_by_year(html: str) -> dict[int, list]:
    """Map each ``Retos y competiciones <año>`` heading to the cards below it."""
    tree = HTMLParser(html or "")
    sections: dict[int, list] = {}
    current_year: int | None = None
    # Un solo selector combinado: ``css`` devuelve los nodos en orden de
    # documento, que es lo que permite asignar cada tarjeta a su encabezado.
    nodes = tree.css(f"h2, {CARD_SELECTOR}") if not isinstance(tree, str) else []
    for node in nodes:
        if (node.tag or "").lower() == "h2":
            match = YEAR_HEADING_RE.search(_node_text(node))
            if match:
                current_year = int(match.group(1))
                sections.setdefault(current_year, [])
            else:
                current_year = None
            continue
        if current_year is None:
            continue
        sections.setdefault(current_year, []).append(node)
    return sections


def latest_year(sections: dict[int, list]) -> int | None:
    """Newest year block present on the page (the one still current)."""
    with_cards = [year for year, cards in sections.items() if cards]
    return max(with_cards) if with_cards else None


def card_detail_url(card, page_url: str) -> str | None:
    """First anchor of the card that resolves to a ficha inside untourism.int."""
    for anchor in card.css("a[href]"):
        href = (anchor.attributes.get("href") or "").strip()
        if not href or href.startswith(("#", "mailto:", "javascript:")):
            continue
        link = urljoin(page_url, href)
        if is_detail_url(link):
            return link.split("#")[0]
    return None


def external_id_for(url: str) -> str | None:
    path = urlparse(url).path.rstrip("/")
    return path.rsplit("/", 1)[-1] or None


@register(SOURCE_KEY)
class UntourismStartupsConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        try:
            final_url, content, content_type = await fetch_httpx_text(
                self.base_url,
                fallback_content_type="text/html",
                timeout_seconds=40,
                retries=1,
                playwright_fallback=False,
            )
        except Exception as exc:
            logger.warning("untourism_fetch_failed", url=self.base_url, error=str(exc))
            return RawSourceResult(
                source_key=self.source_key,
                url=self.base_url,
                content="",
                content_type="text/html",
            )
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url or self.base_url,
            content=content,
            content_type=content_type,
        )

    def parse_html(self, html: str, page_url: str) -> list[OpportunityCandidate]:
        """Parse sincrónico y testeable del listado (sin red)."""
        sections = sections_by_year(html)
        year = latest_year(sections)
        if year is None:
            logger.warning("untourism_no_year_sections", url=page_url)
            return []
        candidates: list[OpportunityCandidate] = []
        seen: set[str] = set()
        for card in sections[year]:
            official_url = card_detail_url(card, page_url)
            title = _node_text(card.css_first(CARD_TITLE_SELECTOR))
            if official_url is None or len(title) < 5 or official_url in seen:
                continue
            seen.add(official_url)
            body = _node_text(card.css_first(CARD_TEXT_SELECTOR))
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=ENTITY,
                    country=COUNTRY,
                    official_url=official_url,
                    language="es",
                    summary=body[:700] or title,
                    description=body[:4000],
                    categories=list(CATEGORIES),
                    topics=[SOURCE_KEY, f"competition-{year}"],
                    raw_text=" — ".join(part for part in (title, body) if part)[:2500],
                    confidence_score=0.65,
                    # El listado no publica fechas de cierre.
                    close_date=None,
                    external_id=external_id_for(official_url),
                )
            )
            if len(candidates) >= MAX_CANDIDATES:
                break
        if not candidates:
            logger.warning("untourism_no_candidates", url=page_url, year=year)
        filled = thin_fill_candidates(candidates)
        return [mark_close_unknown(cand) if cand.close_date is None else cand for cand in filled]

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_html(raw.content, raw.url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(
                ok=False, reason="URL is not a UN Tourism competition page on untourism.int"
            )
        return ValidationResult(ok=True)
