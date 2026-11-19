"""ProInnóvate (StartUp Perú) — concursos de emprendimiento.

Fuente: ``https://startup.proinnovate.gob.pe/concursos/``.

Medición en vivo (2026-11-18)
-----------------------------
* **Transporte**: WordPress con maquetador WPBakery, HTML plano (132.863 bytes).
  Sin navegador y sin API: la lista completa se sirve en el HTML. Una petición
  por corrida.
* **robots.txt**: ``200 text/plain`` (127 bytes): ``User-agent: *`` con
  ``Disallow: /wp-admin/`` y ``Allow: /wp-admin/admin-ajax.php``;
  ``/concursos/`` está permitido.
* **Selectores medidos**: ``div.vc_column-inner`` con
  ``a.nectar-button[href]`` = **13** nodos; 11 son concursos distintos y 2 son
  repeticiones de la misma tarjeta (mismo enlace) → **11 concursos, 0 de
  navegación** (el menú de concursos del sitio vive fuera de esa columna). Se
  deduplica por URL.
* **Fechas**: el listado **no publica ninguna fecha** (0/11). Publica en cambio
  el estado en texto: las 11 tarjetas declaran ``CERRADO`` dentro de
  ``div.wpb_text_column`` y las fichas de detalle dicen "Convocatoria Cerrada".
  La ficha tampoco publica plazo. Por eso:
  * una tarjeta que el sitio declara cerrada **no** produce candidato (mismo
    criterio que `jacobs_foundation`, que descarta ``programme_status: Closed``);
  * un concurso no declarado cerrado sale con ``close_date=None`` + marca
    ``close-date-unknown`` (nunca una fecha inventada).
  Medición de hoy: **0 candidatos** — los 11 concursos están declarados
  cerrados. El conector queda listo para la próxima convocatoria sin tocar
  código.

Dato del sitio, no del conector: el enlace "Más información" es la ficha del
concurso y se usa como ``official_url`` (una de las tarjetas apunta con su
título a otra ficha; el botón es el enlace autoritativo).
"""

from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import urljoin, urlparse

import structlog
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import (
    clean_text,
    extract_close_date_from_labels,
    fetch_httpx_text,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "proinnovate-startup"
BASE_URL = "https://startup.proinnovate.gob.pe/concursos/"
ENTITY = "ProInnóvate (PRODUCE) — StartUp Perú"
COUNTRY = "Peru"
REGION = "Latin America"
ALLOWED_DOMAINS = ("startup.proinnovate.gob.pe",)
CATEGORIES = ["innovation", "entrepreneurship", "startups", "convocatorias", "peru"]

#: Tarjeta de concurso (medido: 13 nodos, 11 concursos únicos).
CARD_SELECTOR = "div.vc_column-inner"
#: Ficha de concurso: ``/concursos/<slug>/``.
DETAIL_PATH_RE = re.compile(r"^/concursos/[a-z0-9-]+/?$")
#: Vocabulario de estado del propio sitio (medido en las 11 tarjetas y fichas).
CLOSED_MARKERS = ("cerrado", "cerrada")
#: El listado no publica plazo; si algún día lo publica, estas son las etiquetas.
CLOSE_DATE_LABELS = ("Fecha de cierre", "Cierre", "Deadline")

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown — la tarjeta de StartUp Perú no "
    "publica plazo; verificar la convocatoria en la ficha oficial]"
)

MAX_CANDIDATES = 30
REQUEST_TIMEOUT_SECONDS = 30


def is_detail_url(url: str) -> bool:
    """True cuando *url* es una ficha ``/concursos/<slug>/`` del propio host."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return bool(DETAIL_PATH_RE.match(parsed.path))


def canonical_url(url: str) -> str:
    """Quita query/fragment y normaliza la barra final."""
    parsed = urlparse(url)
    path = parsed.path.rstrip("/") + "/"
    return f"{parsed.scheme}://{parsed.netloc}{path}"


def slug_of(url: str) -> str:
    return urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]


def is_closed_card(text: str | None) -> bool:
    """True cuando la tarjeta declara el concurso cerrado en el texto del sitio."""
    normalized = (text or "").lower()
    return any(marker in normalized for marker in CLOSED_MARKERS)


def parse_deadline(text: str | None) -> datetime | None:
    """Plazo publicado por la tarjeta (hoy 0/11: el sitio no lo publica)."""
    if not text:
        return None
    return extract_close_date_from_labels(text, labels=CLOSE_DATE_LABELS)


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Marca explícita de cierre desconocido — nunca una fecha inventada."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"[:700]
    return candidate


@register(SOURCE_KEY)
class ProinnovateStartupConnector:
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
            timeout_seconds=REQUEST_TIMEOUT_SECONDS,
            retries=1,
        )
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=content,
            content_type=content_type,
        )

    def parse_html(self, html: str, page_url: str) -> list[OpportunityCandidate]:
        """Parse sincrónico y testeable del listado (sin red)."""
        tree = HTMLParser(html or "")
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, datetime | None] = {}
        seen: set[str] = set()
        for card in tree.css(CARD_SELECTOR):
            anchor = card.css_first("a.nectar-button[href]")
            if anchor is None:
                # Columna del maquetador sin botón de ficha: no es concurso.
                continue
            href = (anchor.attributes.get("href") or "").strip()
            if not href or href.startswith(("#", "mailto:", "javascript:")):
                continue
            link = urljoin(page_url, href)
            if not is_detail_url(link):
                continue
            official_url = canonical_url(link)
            if official_url in seen:
                # Tarjeta repetida por el maquetador (mismo enlace).
                continue
            seen.add(official_url)

            card_text = clean_text(card.text())
            if is_closed_card(card_text):
                # El propio sitio declara el concurso cerrado: no es oportunidad.
                continue
            title_node = card.css_first("p.vc_custom_heading a")
            title = clean_text(title_node.text()) if title_node is not None else ""
            if len(title) < 5:
                continue

            close_date = parse_deadline(card_text)
            authoritative[official_url] = close_date

            candidate = OpportunityCandidate(
                title=title[:180],
                entity=ENTITY,
                country=COUNTRY,
                region=REGION,
                official_url=official_url,
                language="es",
                summary=card_text[:700] or title,
                categories=list(CATEGORIES),
                topics=[SOURCE_KEY],
                raw_text=card_text[:2500] or title,
                confidence_score=0.75,
                close_date=close_date,
                application_url=official_url,
                external_id=slug_of(official_url),
            )
            candidates.append(candidate)
            if len(candidates) >= MAX_CANDIDATES:
                break

        filled = thin_fill_candidates(candidates)
        restored: list[OpportunityCandidate] = []
        for candidate in filled:
            # `thin_fill` tomaría cualquier fecha del texto de la tarjeta: sólo
            # las etiquetas declaradas deciden el cierre y la tarjeta no publica
            # apertura.
            candidate.close_date = authoritative.get(candidate.official_url)
            candidate.open_date = None
            restored.append(candidate if candidate.close_date else mark_close_unknown(candidate))
        return restored

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        if not raw.content:
            return []
        return self.parse_html(raw.content, raw.url or self.base_url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not a StartUp Perú concurso")
        return ValidationResult(ok=True)
