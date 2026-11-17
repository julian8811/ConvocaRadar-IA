"""AKA — Research Council of Finland, calls for applications.

Fuente: ``https://www.aka.fi/en/research-funding/apply-for-funding/calls-for-applications/``
— listado HTML servido (sin JS) con un bloque ``div.application-box`` por
convocatoria: título y ficha en ``h3 > a``, apertura en ``div.app-start``
(``Call opens 21 Oct 2026``) y cierre en ``div.app-end``
(``Call closes 18 Nov 2026 at 23.59 Finnish time``).

Transporte (verificado en vivo, 2026-11-17): HTTP plano, 200 y 49 KB, 11 bloques
y 10 con fecha de cierre real. Se probaron antes ``/rss``, ``/feed``,
``/api/`` y ``?feed=rss2``: 404 todos; el sitio sólo publica
``https://www.aka.fi/Sitemap.xml`` (1,3 MB). Con eso, el listado HTML es el
transporte que trae las fechas.

``robots.txt`` legible (200, 63 bytes): ``User-agent: *`` + ``Allow: /`` con el
sitemap declarado, así que el listado está permitido.

Fechas: ``extract_open_date`` / ``extract_close_date`` sobre el texto de cada
bloque. Un cierre sin día (``Early November (pre-proposals)``) no produce fecha:
el candidato sale con ``close_date=None`` y la marca ``close-date-unknown``.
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
    extract_close_date,
    extract_open_date,
    fetch_httpx_text,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "aka-finland"
BASE_URL = "https://www.aka.fi/en/research-funding/apply-for-funding/calls-for-applications/"
ENTITY = "Research Council of Finland (AKA)"
COUNTRY = "Finland"
ALLOWED_DOMAINS = ("aka.fi", "www.aka.fi")
CATEGORIES = ["grants", "research", "finland"]

# Ficha de convocatoria: cuelga de /calls-for-applications/. El propio listado y
# las páginas hermanas (A–Z de guías, how-to-apply) quedan fuera por path.
DETAIL_PATH_RE = re.compile(r"^/en/research-funding/apply-for-funding/calls-for-applications/.+")

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown — la convocatoria no publica día "
    "de cierre; verificar en la página oficial]"
)

MAX_CANDIDATES = 60


def is_detail_url(url: str) -> bool:
    """True when *url* is an AKA call page under /calls-for-applications/."""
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


def slug_of(url: str) -> str:
    return urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]


def _cell_text(node) -> str:
    return clean_text(node.text()) if node is not None else ""


@register(SOURCE_KEY)
class AkaFinlandConnector:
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
        """Offline, testable parse of the calls listing."""
        tree = HTMLParser(html)
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, tuple[datetime | None, datetime | None]] = {}
        seen: set[str] = set()
        group = ""
        for box in tree.css("div.application-box"):
            anchor = box.css_first("h3 a[href]")
            if anchor is None:
                continue
            href = (anchor.attributes.get("href") or "").strip()
            if not href:
                continue
            official_url = urljoin(page_url, href)
            if not is_detail_url(official_url) or official_url in seen:
                continue
            title = clean_text(anchor.text())
            if len(title) < 8:
                continue
            seen.add(official_url)
            heading = box.css_first("h2.application-title")
            if heading is not None:
                group = clean_text(heading.text())
            open_date = extract_open_date(_cell_text(box.css_first("div.app-start")))
            close_date = extract_close_date(_cell_text(box.css_first("div.app-end")))
            block_text = clean_text(box.text())
            authoritative[official_url] = (open_date, close_date)
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=ENTITY,
                    country=COUNTRY,
                    official_url=official_url,
                    summary=block_text[:700] or title,
                    categories=list(CATEGORIES),
                    topics=[SOURCE_KEY, *([group] if group else [])],
                    raw_text=block_text[:2500] or title,
                    confidence_score=0.76,
                    open_date=open_date,
                    close_date=close_date,
                    external_id=slug_of(official_url),
                )
            )
            if len(candidates) >= MAX_CANDIDATES:
                break
        filled = thin_fill_candidates(candidates)
        restored: list[OpportunityCandidate] = []
        for candidate in filled:
            # `thin_fill` never decides a date this connector did not read from
            # its own date cell: a cell without a date stays None (+ mark).
            open_date, close_date = authoritative.get(candidate.official_url, (None, None))
            candidate.open_date = open_date
            candidate.close_date = close_date
            restored.append(mark_close_unknown(candidate) if close_date is None else candidate)
        return restored

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_html(raw.content, raw.url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not an AKA call page")
        return ValidationResult(ok=True)
