"""EIT (European Institute of Innovation & Technology) opportunities connector.

Fuente: ``https://www.eit.europa.eu/our-activities/opportunities`` — listado
Drupal servido en HTML (verificado en vivo el 2026-11-17: 102 KB, 15
``div.views-row``, 10 con enlace de detalle).

Estructura verificada (por tarjeta, no por texto)
-------------------------------------------------
``div.views-row`` → ``.teaser-title a[href]`` (título + ficha) y
``.dates-kics`` → ``.event-dates`` → ``.start-date`` / ``.end-date``, con el
formato ``dd/mm/yyyy<span>hh.mm - CET</span>``. Las comunidades (``KIC``) van en
``.teaser-kics``. La fila promocional sin ``.teaser-title`` no produce
candidato, y las páginas hermanas del menú
(``/our-activities/opportunities/about-eu-public-procurement``,
``/invitations-designated-kics``, ``call-eit-knowledge-and-innovation-communities``)
se excluyen por construcción (se parsean tarjetas, no enlaces sueltos) y además
por lista negra explícita.

Fechas: ``close_date`` = ``extract_close_date`` del bloque de cierre y
``open_date`` = ``extract_open_date`` del par apertura+cierre (el helper
compartido asigna la menor a la apertura). Si una tarjeta no publica fechas, el
candidato sale con ``close_date=None`` y la marca ``close-date-unknown``: nunca
una fecha inventada.

Descubrimiento de transporte: antes de escribir selectores se probaron RSS y
JSON. ``/rss.xml`` y ``/jsonapi`` responden ``404`` (Drupal sin esos módulos
expuestos) y ``?_format=json`` no aplica a una vista renderizada, así que la
fuente es HTML plano: **no** necesita navegador ni Playwright, y CI no depende
de Chromium.

Política: ``robots.txt`` legible (``200 text/plain``, Drupal por defecto) y no
prohíbe ``/our-activities/opportunities`` (sólo ``/core/``, ``/profiles/`` y
READMEs de terceros). Una sola petición por corrida.

Anti-bot: no se observó marcador de WAF en el listado (medido). Si algún día
aparece, se aplica la regla estructural de ``caf.py`` — marcador **y** cero
enlaces de detalle —, nunca el marcador solo.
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
    extract_open_date,
    fetch_httpx_text,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "eit-opportunities"
BASE_URL = "https://www.eit.europa.eu/our-activities/opportunities"
ENTITY = "EIT — European Institute of Innovation & Technology"
COUNTRY = "European Union"
REGION = "Europe"
ALLOWED_DOMAINS = ("eit.europa.eu", "www.eit.europa.eu")
CATEGORIES = ["innovation", "convocatorias", "european-union"]

# Ficha de oportunidad dentro del listado.
DETAIL_PATH_RE = re.compile(r"^/our-activities/opportunities/[^/?#]+/?$")
# Páginas del menú que comparten el path pero no son oportunidades (medido).
NON_OPPORTUNITY_SLUGS = frozenset(
    {
        "about-eu-public-procurement",
        "call-eit-knowledge-and-innovation-communities",
        "invitations-designated-kics",
    }
)

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown — verificar vigencia en la página oficial]"
)

MAX_CANDIDATES = 60
REQUEST_TIMEOUT_SECONDS = 30


def is_detail_url(url: str) -> bool:
    """True when *url* is an EIT opportunity detail page."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    if not DETAIL_PATH_RE.match(parsed.path):
        return False
    return parsed.path.rstrip("/").rsplit("/", 1)[-1] not in NON_OPPORTUNITY_SLUGS


def canonical_url(url: str) -> str:
    """Drop query/fragment and normalise the trailing slash."""
    parsed = urlparse(url)
    path = parsed.path.rstrip("/") + "/"
    return f"{parsed.scheme}://{parsed.netloc}{path}"


def slug_of(url: str) -> str:
    return urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit "unknown close date" mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    if "desconocido" not in (candidate.summary or "").lower():
        candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


def _node_text(node) -> str:
    return clean_text(node.text()) if node is not None else ""


@register(SOURCE_KEY)
class EitOpportunitiesConnector:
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
        """Sync, testable parse of the listing (no network)."""
        tree = HTMLParser(html or "")
        candidates: list[OpportunityCandidate] = []
        seen: set[str] = set()
        for row in tree.css("div.views-row"):
            anchor = row.css_first(".teaser-title a[href]")
            if anchor is None:
                # Fila promocional/vacía del carrusel: no es una oportunidad.
                continue
            href = (anchor.attributes.get("href") or "").strip()
            if not href or href.startswith(("#", "mailto:", "javascript:")):
                continue
            link = urljoin(page_url, href)
            if not is_detail_url(link):
                continue
            title = clean_text(anchor.text())
            if len(title) < 4:
                continue
            official_url = canonical_url(link)
            if official_url in seen:
                continue
            seen.add(official_url)

            start_text = _node_text(row.css_first(".event-dates .start-date"))
            end_text = _node_text(row.css_first(".event-dates .end-date"))
            close_date = extract_close_date(end_text) if end_text else None
            # El par apertura+cierre en el mismo texto deja que el helper
            # compartido asigne la fecha menor a la apertura.
            date_text = " ".join(part for part in (start_text, end_text) if part)
            open_date = extract_open_date(date_text) if date_text else None
            kics = [
                clean_text(node.text())
                for node in row.css(".teaser-kics")
                if clean_text(node.text())
            ]

            summary_bits = []
            if start_text:
                summary_bits.append(f"apertura: {start_text}")
            if end_text:
                summary_bits.append(f"cierre: {end_text}")
            if kics:
                summary_bits.append("KIC: " + ", ".join(kics))

            candidate = OpportunityCandidate(
                title=title[:180],
                entity=ENTITY,
                country=COUNTRY,
                region=REGION,
                official_url=official_url,
                summary=" · ".join(summary_bits)[:700] or title,
                categories=list(CATEGORIES),
                topics=[SOURCE_KEY, *kics],
                raw_text=clean_text(row.text())[:2500] or title,
                confidence_score=0.8,
                open_date=open_date,
                close_date=close_date,
                application_url=official_url,
                external_id=slug_of(official_url),
            )
            candidates.append(candidate)
            if len(candidates) >= MAX_CANDIDATES:
                break

        filled = thin_fill_candidates(candidates)
        return [mark_close_unknown(cand) if cand.close_date is None else cand for cand in filled]

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_html(raw.content, raw.url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not an EIT opportunity page")
        return ValidationResult(ok=True)
