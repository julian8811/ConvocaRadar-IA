"""FCT — Fundação para a Ciência e a Tecnologia, concursos abertos.

Fuente: ``https://www.fct.pt/concursos/?tab=open`` — listado HTML servido con un
``<article class="calendar">`` por concurso (título en
``h2.calendar__title span.calendar__title__link``, ficha en el ``<a href>`` de la
tarjeta). El listado sólo publica ``Data Limite`` como mes/año: el día va como
imagen (``number-1.svg``/``number-9.svg`` con ``alt`` escrito en portugués,
"dezanove"), así que no es un dato legible por máquina.

Transporte (verificado en vivo, 2026-11-17): HTTP plano. Listado 200 y 101 KB con
4 concursos abiertos; cada ficha (``/concursos/<slug>``) trae el bloque real
``div.single-call__sidebar > div.timeline > ul > li`` con
``<b>04 novembro 2026 (09h)</b><br>Abertura de candidaturas`` y
``<b>20 janeiro 2027 (13h)</b><br>Encerramento das candidaturas``. Con eso las
fechas completas se leen de la ficha, no del listado. Se probaron antes
``/rss`` (200 pero HTML del propio sitio), ``/feed``, ``/feed/``,
``?feed=rss2`` (404 con ``Content-Type: application/rss+xml``),
``/sitemap.xml`` (200, índice) y ``/wp-json/wp/v2/types``: el WordPress no expone
ningún tipo de contenido para concursos (sólo ``post``/``page`` y bloques de
Elementor), así que la API REST no sirve y se usa el HTML.

``robots.txt`` legible (200, 115 bytes): sólo ``/wp-admin/`` y ``/wp-login.php``;
``/concursos/`` no está cubierto.

Fechas: ``extract_close_date("Deadline: 20 janeiro 2027 (13h)")`` y
``extract_open_date("Opening date: 04 novembro 2026 (09h)")`` — el mes portugués
lo resuelve ``dateparser`` (idioma ``pt``) que ya usa ``common``. Sin bloque de
tiempos, o con "A anunciar", el candidato sale con ``close_date=None`` y la
marca ``close-date-unknown``.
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

SOURCE_KEY = "fct-portugal"
BASE_URL = "https://www.fct.pt/concursos/?tab=open"
ENTITY = "Fundação para a Ciência e a Tecnologia (FCT)"
COUNTRY = "Portugal"
ALLOWED_DOMAINS = ("fct.pt", "www.fct.pt")
CATEGORIES = ["grants", "research", "portugal"]

# Ficha de concurso: /concursos/<slug>. El propio listado (/concursos/), los
# avisos (/avisos/) y la home quedan fuera.
DETAIL_PATH_RE = re.compile(r"^/concursos/[^/?#]+/?$")

# Presupuesto de fichas por corrida: el listado abierto ronda las 4 entradas y
# el presupuesto por fuente es de 90 s.
MAX_DETAIL_PAGES = 8
MAX_CANDIDATES = 40

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown — el concurso no publica fecha de "
    "encerramento; verificar en la ficha oficial]"
)


def is_detail_url(url: str) -> bool:
    """True when *url* is an FCT call page under /concursos/."""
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


def timeline_dates(html: str) -> tuple[datetime | None, datetime | None]:
    """Read ``(open_date, close_date)`` from the call timeline block.

    Every ``<li>`` holds ``<b>date</b><br>label``; the label decides which side
    of the window it is. Returns ``(None, None)`` when the block is missing or
    the label is one we do not map.
    """
    tree = HTMLParser(html)
    timeline = tree.css_first("div.timeline")
    if timeline is None:
        return None, None
    open_date = None
    close_date = None
    for item in timeline.css("li"):
        value_node = item.css_first("b")
        value = clean_text(value_node.text()) if value_node is not None else ""
        if not value:
            continue
        label = clean_text(item.text()).replace(value, "", 1).strip()
        lowered = label.lower()
        if "ncerramento" in lowered or "limite" in lowered:
            close_date = extract_close_date(f"Deadline: {value}") or close_date
        elif "bertura" in lowered:
            open_date = extract_open_date(f"Opening date: {value}") or open_date
    return open_date, close_date


def listing_cards(html: str, page_url: str) -> list[tuple[str, str]]:
    """Return ``(title, absolute_url)`` for every call card in the listing."""
    tree = HTMLParser(html)
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for card in tree.css("article.calendar"):
        anchor = card.css_first("a[href]")
        if anchor is None:
            continue
        href = (anchor.attributes.get("href") or "").strip()
        if not href:
            continue
        official_url = urljoin(page_url, href)
        if not is_detail_url(official_url) or official_url in seen:
            continue
        title_node = card.css_first("h2.calendar__title")
        title = clean_text(title_node.text() if title_node is not None else anchor.text())
        if len(title) < 8:
            continue
        seen.add(official_url)
        out.append((title, official_url))
    return out


@register(SOURCE_KEY)
class FctPortugalConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        final_url, listing, content_type = await fetch_httpx_text(
            self.base_url,
            fallback_content_type="text/html",
            timeout_seconds=30,
            retries=2,
        )
        # The listing only carries month/year; each sheet carries the full
        # window, so fetch the sheets here (fetch owns all network I/O).
        detail_pages: dict[str, str] = {}
        for _title, url in listing_cards(listing, final_url)[:MAX_DETAIL_PAGES]:
            try:
                _, detail_html, _ = await fetch_httpx_text(
                    url,
                    fallback_content_type="text/html",
                    timeout_seconds=20,
                    retries=1,
                    playwright_fallback=False,
                )
            except Exception as exc:  # a single dead sheet never sinks the run
                logger.warning("fct_concurso_detail_failed", url=url, error=str(exc))
                continue
            detail_pages[url] = detail_html
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=listing,
            content_type=content_type,
            metadata={"detail_pages": detail_pages},
        )

    def parse_html(
        self,
        html: str,
        page_url: str,
        detail_pages: dict[str, str] | None = None,
    ) -> list[OpportunityCandidate]:
        """Offline, testable parse of the open-calls listing."""
        details = detail_pages or {}
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, tuple[datetime | None, datetime | None]] = {}
        for title, official_url in listing_cards(html, page_url)[:MAX_CANDIDATES]:
            detail_html = details.get(official_url) or ""
            open_date, close_date = timeline_dates(detail_html) if detail_html else (None, None)
            summary = ""
            if detail_html:
                tree = HTMLParser(detail_html)
                first_para = tree.css_first("div.single-call__inner p, article p")
                if first_para is not None:
                    summary = clean_text(first_para.text())
            authoritative[official_url] = (open_date, close_date)
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=ENTITY,
                    country=COUNTRY,
                    official_url=official_url,
                    summary=(summary or title)[:700],
                    categories=list(CATEGORIES),
                    topics=[SOURCE_KEY],
                    raw_text=(summary or title)[:2500],
                    confidence_score=0.78,
                    open_date=open_date,
                    close_date=close_date,
                    external_id=slug_of(official_url),
                )
            )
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
        detail_pages = raw.metadata.get("detail_pages") if raw.metadata else None
        return self.parse_html(
            raw.content,
            raw.url,
            detail_pages if isinstance(detail_pages, dict) else None,
        )

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not an FCT call page")
        return ValidationResult(ok=True)
