"""ANR (Agence Nationale de la Recherche) — appels à projets.

Fuente: ``https://anr.fr/fr/appels/`` — listado HTML servido (sin JS) con una
tarjeta ``div.card.appel`` por convocatoria. Cada tarjeta trae el rango de
fechas en ``div.date`` (``16/11/2026 - 25/05/2027``), el título y la ficha en
``h2 > a`` y el resumen en ``div.abstract``.

Transporte (verificado en vivo, 2026-11-17): HTTP plano alcanza; 493 KB y 23
tarjetas, 17 con rango numérico dd/mm/aaaa. El feed RSS del sitio
(``https://anr.fr/rss/?aap``, 20 ítems) se probó primero y **se descarta**: el
``robots.txt`` prohíbe ``/rss/`` y el feed sólo publica la fecha de publicación,
no el cierre. El listado es el transporte correcto y permitido.

``robots.txt`` legible (200, 569 bytes): prohíbe ``/rss/``, ``/*?q=`` y rutas de
búsqueda; ``/fr/appels/`` no está cubierto, así que una petición diaria es
conforme. Ojo: el WAF del sitio corta la conexión (``SSL_ERROR_SYSCALL``) con
la cadena ``Chrome/125.0.0.0`` en el User-Agent —medido: 3/3 fallos con 125,
3/3 OK con 126—, por eso el conector fija un UA estable y no usa el pool
aleatorio de ``fetch_httpx_text``.

Fechas: el rango de la tarjeta se parte en apertura y cierre y cada mitad pasa
por ``extract_open_date`` / ``extract_close_date``. Las pre-annonces publican
una ventana mes-a-mes (``Décembre 2026 - Février 2027``): no hay día, así que
el candidato sale con ``close_date=None`` y la marca ``close-date-unknown``,
nunca con una fecha inventada.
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

SOURCE_KEY = "anr-france"
BASE_URL = "https://anr.fr/fr/appels/"
ENTITY = "Agence Nationale de la Recherche (ANR)"
COUNTRY = "France"
ALLOWED_DOMAINS = ("anr.fr", "www.anr.fr")
CATEGORIES = ["grants", "research", "france"]

# Ficha de convocatoria del propio listado. El listado en vivo mezcla dos
# rutas reales de ficha (medido 2026-11-17: 17 tarjetas en /fr/detail/call/ y 6
# en /fr/france-2030/france2030/call/). El listado, las páginas de resultados
# (/fr/resultats-de-laapg/) y el buscador quedan fuera de ambos paths.
DETAIL_PATH_RE = re.compile(r"^/fr/(?:detail/call|france-2030/france2030/call)/[^/]+/?$")

# UA estable: el WAF de anr.fr aborta la conexión TLS con "Chrome/125.0.0.0"
# en el UA (medido 2026-11-17: 125 → 0 bytes, 126 → 200). El pool aleatorio de
# fetch_httpx_text elige 4 de 8 variantes con esa cadena, así que se fija.
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

# Rango de la tarjeta: "16/11/2026 - 25/05/2027" (dd/mm/aaaa) o ventana
# mes-a-mes ("Décembre 2026 - Février 2027"), que no lleva día.
_NUMERIC_DAY_RE = re.compile(r"\b\d{1,2}/\d{1,2}/\d{4}\b")

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown — la convocatoria sólo publica "
    "ventana mes-a-mes; verificar en la página oficial]"
)

MAX_CANDIDATES = 60


def is_detail_url(url: str) -> bool:
    """True when *url* is an ANR call sheet under /fr/detail/call/."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return bool(DETAIL_PATH_RE.match(parsed.path))


def split_window(text: str) -> tuple[str, str]:
    """Split a card date window into ``(open_raw, close_raw)``.

    Returns ``("", "")`` when the cell carries no recognisable range, so the
    caller leaves both dates empty instead of guessing.
    """
    value = clean_text(text)
    if not value:
        return "", ""
    match = _NUMERIC_DAY_RE.search(value)
    if not match:
        return "", ""
    first = match.group(0)
    rest = value[match.end() :]
    second_match = _NUMERIC_DAY_RE.search(rest)
    if not second_match:
        return first, first
    return first, second_match.group(0)


def window_dates(text: str) -> tuple[datetime | None, datetime | None]:
    """Parse a card window through the shared date extractors."""
    open_raw, close_raw = split_window(text)
    open_date = extract_open_date(f"Opening date: {open_raw}") if open_raw else None
    close_date = extract_close_date(f"Deadline: {close_raw}") if close_raw else None
    return open_date, close_date


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit unknown-close mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


def slug_of(url: str) -> str:
    return urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]


@register(SOURCE_KEY)
class AnrFranceConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        final_url, content, content_type = await fetch_httpx_text(
            self.base_url,
            headers={"User-Agent": BROWSER_UA},
            fallback_content_type="text/html",
            timeout_seconds=30,
            retries=2,
            playwright_fallback=False,
        )
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=content,
            content_type=content_type,
        )

    def parse_html(self, html: str, page_url: str) -> list[OpportunityCandidate]:
        """Offline, testable parse of the call listing."""
        tree = HTMLParser(html)
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, tuple[datetime | None, datetime | None]] = {}
        seen: set[str] = set()
        for card in tree.css("div.card.appel"):
            anchor = card.css_first("h2 a[href]")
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
            date_node = card.css_first("div.date")
            open_date, close_date = window_dates(date_node.text() if date_node else "")
            abstract = card.css_first("div.abstract")
            summary = clean_text(abstract.text()) if abstract is not None else ""
            tag_node = card.css_first("span.tag-type")
            tag = clean_text(tag_node.text()) if tag_node is not None else ""
            raw_text = clean_text(card.text())
            authoritative[official_url] = (open_date, close_date)
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=ENTITY,
                    country=COUNTRY,
                    official_url=official_url,
                    summary=(summary or raw_text)[:700] or title,
                    categories=list(CATEGORIES),
                    topics=[SOURCE_KEY, *([tag] if tag else [])],
                    raw_text=raw_text[:2500] or title,
                    confidence_score=0.74,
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
            return ValidationResult(ok=False, reason="URL is not an ANR call sheet")
        return ValidationResult(ok=True)
