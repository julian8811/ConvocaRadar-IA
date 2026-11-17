"""CIHR — Canadian Institutes of Health Research, upcoming funding opportunities.

Fuente: ``https://cihr-irsc.gc.ca/e/51605.html`` — página HTML servida con dos
paneles ``<details>`` (avisos de convocatorias próximas y publicadas) y un
``<li><a href="<id>.html">título</a></li>`` por aviso. Cada aviso es una ficha
propia en el mismo dominio (``/e/54836.html``).

Transporte (verificado en vivo, 2026-11-17): HTTP plano, 200 y 17,7 KB, 13
avisos enlazados. Se probaron antes ``/rss``, ``/rss.xml``, ``/sitemap.xml``,
``/en/rss.xml`` y ``/e/rss.xml``: 404 todos. No hay feed ni API pública.

``robots.txt`` legible (200, 371 bytes): prohíbe ``/cgi-bin/``,
``/web/social_media``, ``/web/secure``, ``/lms/`` y dos PDF puntuales; ``/e/``
no está cubierto, así que el listado es accesible.

Fechas: **esta página no publica ninguna**. Los plazos reales (``Application
Deadline: February 2027`` / ``April 2027``, casi siempre mes-año, a veces
"Winter 2027") viven en los avisos de detalle y, sobre todo, en ResearchNet
(``www.researchnet-recherchenet.ca``), un host de terceros que no está en
``allowed_domains``. Medido en las 12 fichas de detalle del listado: sólo 2
tenían un día completo y en ambos casos ``extract_close_date`` devolvía la
"Funding Start Date", no el plazo; por eso el conector NO inventa cierre: emite
``close_date=None`` con la marca ``close-date-unknown`` y lo dice en el resumen.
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

SOURCE_KEY = "cihr-canada"
BASE_URL = "https://cihr-irsc.gc.ca/e/51605.html"
ENTITY = "Canadian Institutes of Health Research (CIHR)"
COUNTRY = "Canada"
ALLOWED_DOMAINS = ("cihr-irsc.gc.ca",)
CATEGORIES = ["health", "research", "grants", "canada"]

# Ficha de aviso: /e/<id>.html en el propio dominio. La home, el índice de
# publicación (``index.html``) y las páginas temáticas quedan fuera.
DETAIL_PATH_RE = re.compile(r"^/e/\d+\.html$")

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown — CIHR publica el plazo en "
    "ResearchNet; este aviso sólo anuncia la convocatoria]"
)

MAX_CANDIDATES = 40


def is_detail_url(url: str) -> bool:
    """True when *url* is a CIHR notice page under /e/."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return bool(DETAIL_PATH_RE.match(parsed.path))


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit unknown-close mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


def notice_id(url: str) -> str:
    return urlparse(url).path.rsplit("/", 1)[-1].split(".")[0]


@register(SOURCE_KEY)
class CihrCanadaConnector:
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
            retries=2,
        )
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=content,
            content_type=content_type,
        )

    def parse_html(self, html: str, page_url: str) -> list[OpportunityCandidate]:
        """Offline, testable parse of the notice listing."""
        tree = HTMLParser(html)
        candidates: list[OpportunityCandidate] = []
        seen: set[str] = set()
        for panel in tree.css("details"):
            summary_node = panel.css_first("summary")
            panel_name = clean_text(summary_node.text()) if summary_node is not None else ""
            for anchor in panel.css("li a[href]"):
                href = (anchor.attributes.get("href") or "").strip()
                if not href:
                    continue
                official_url = urljoin(page_url, href)
                if not is_detail_url(official_url) or official_url in seen:
                    continue
                title = clean_text(anchor.text())
                if len(title) < 12:
                    continue
                seen.add(official_url)
                candidates.append(
                    OpportunityCandidate(
                        title=title[:180],
                        entity=ENTITY,
                        country=COUNTRY,
                        official_url=official_url,
                        summary=title[:700],
                        categories=list(CATEGORIES),
                        topics=[SOURCE_KEY, *([panel_name] if panel_name else [])],
                        raw_text=title[:2500],
                        confidence_score=0.7,
                        external_id=notice_id(official_url),
                    )
                )
                if len(candidates) >= MAX_CANDIDATES:
                    break
            if len(candidates) >= MAX_CANDIDATES:
                break
        filled = thin_fill_candidates(candidates)
        restored: list[OpportunityCandidate] = []
        for candidate in filled:
            # CIHR does not publish deadlines on this page: never take one from
            # the notice title (`thin_fill` would) or from anywhere else.
            candidate.open_date = None
            candidate.close_date = None
            restored.append(mark_close_unknown(candidate))
        return restored

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_html(raw.content, raw.url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not a CIHR notice page")
        return ValidationResult(ok=True)
