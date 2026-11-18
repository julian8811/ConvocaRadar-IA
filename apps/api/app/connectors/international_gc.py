"""Global Affairs Canada — current funding opportunities for international assistance.

Fuente: ``https://www.international.gc.ca/world-monde/funding-financement/open_calls-appels_ouverts.aspx``
(lang=eng). GAC publica allí **dos** tablas: "Current and upcoming funding
opportunities" y "Closed funding opportunities". La primera es la única que
produce candidatos; la segunda es un histórico con fechas de cierre de 2022 en
adelante y **nunca** debe emitir nada.

La tabla vigente tiene cinco columnas: *Funding opportunity* (con el enlace a la
ficha), *Status*, *Application closing date*, *Geographic focus* y
*Organization eligibility*. Es justamente la columna *Geographic focus* la que
la distingue de la tabla de cerradas, que sólo trae tres columnas (sin foco
geográfico): de ahí sale el criterio de selección de la tabla, no del orden.

Transporte y acceso (verificado en vivo, 2026-11-18): HTTP plano, 200
``text/html``, 36,8 KB; la sección se alcanza desde el hub
``/world-monde/funding-financement/index.aspx`` → "Canadian funding for
international development projects" → "Funding opportunities for international
assistance". ``robots.txt`` legible (200, ``text/plain``, 1.362 bytes): prohíbe
``/*_draft/``, ``/_admin/``, ``/includes/``, ``/styles/``, ``wbdisable=true`` y
varios directorios de trabajo; la página del listado y las fichas
``.aspx`` no están prohibidas. Sin login ni WAF. Una petición por corrida.

Fechas: sólo la celda *Application closing date* decide el ``close_date``. Los
valores ``N/A``, ``Various`` y equivalentes significan **que la fuente no
publica día de cierre**: el candidato sale con ``close_date=None`` y la marca
``close-date-unknown``, nunca con la fecha de publicación ni con una fecha
tomada de otra columna (el foco geográfico menciona países, y la elegibilidad
puede citar años). La página no publica fecha de apertura, así que
``open_date`` queda en ``None``. La fecha autoritativa se restaura **después**
de ``thin_fill_candidates``.

``official_url`` es la ficha dentro de ``international.gc.ca``. Los enlaces de
terceros que aparecen en la tabla (la lista de países ODA de la OCDE y el portal
CanadaBuys) no son URL de la fuente ni entran en ``allowed_domains``.
"""

from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import urljoin, urlparse

import structlog
from selectolax.lexbor import LexborHTMLParser as HTMLParser
from selectolax.lexbor import LexborNode

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import (
    clean_text,
    normalize_text,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "international-gc-ca"
BASE_URL = (
    "https://www.international.gc.ca/world-monde/funding-financement/"
    "open_calls-appels_ouverts.aspx?lang=eng"
)
ENTITY = "Global Affairs Canada (GAC)"
COUNTRY = "Canada"
ALLOWED_DOMAINS = ("international.gc.ca", "www.international.gc.ca")
CATEGORIES = ["grants", "development", "international", "canada"]

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown -- la tabla no publica dia de cierre "
    "para esta oportunidad (N/A o Various); verificar en la ficha oficial]"
)

# Ficha de la convocatoria dentro del propio GAC.
DETAIL_PATH_RE = re.compile(r"^/world-monde/funding-financement/[a-z0-9_.-]+\.aspx$", re.IGNORECASE)
LISTING_PATH_SUFFIX = "open_calls-appels_ouverts.aspx"

MAX_CANDIDATES = 12

_MONTHS = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}

# "November 24, 2026" / "Nov. 24, 2026" / "2026-08-11"
_LONG_DATE_RE = re.compile(r"([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})")
_ISO_DATE_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")

# Celdas que declaran explícitamente que no hay día de cierre publicado.
NO_DATE_VALUES = {"n/a", "na", "varios", "various", "tbd", "por confirmar"}


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit unknown-close mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


def is_detail_url(url: str) -> bool:
    """True when *url* is a GAC funding-opportunity sheet (not the listing)."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    if parsed.path.lower().endswith(LISTING_PATH_SUFFIX):
        return False
    return bool(DETAIL_PATH_RE.match(parsed.path))


def parse_closing_date(value: str | None) -> datetime | None:
    """Parse the *Application closing date* cell; ``None`` when it publishes none.

    ``N/A`` and ``Various`` are explicit "no closing day published" values, so
    they return ``None`` and the caller marks the candidate. Nothing is inferred
    from neighbouring cells.
    """
    text = clean_text(value)
    if not text or normalize_text(text) in NO_DATE_VALUES:
        return None
    iso = _ISO_DATE_RE.search(text)
    if iso is not None:
        try:
            return datetime(int(iso.group(1)), int(iso.group(2)), int(iso.group(3)))
        except ValueError:
            return None
    long_form = _LONG_DATE_RE.search(text)
    if long_form is not None:
        month = _MONTHS.get(long_form.group(1)[:3].lower())
        if month is not None:
            try:
                return datetime(int(long_form.group(3)), month, int(long_form.group(2)))
            except ValueError:
                return None
    return None


def _is_current_table(table: LexborNode) -> bool:
    """The current/upcoming table is the one with a *Geographic focus* column."""
    return any(
        "geographic focus" in normalize_text(header.text()) for header in table.css("thead th")
    )


def _cell(row: LexborNode, index: int) -> str:
    cells = row.css("td")
    if index >= len(cells):
        return ""
    return clean_text(cells[index].text())


def _row_link(row: LexborNode, page_url: str) -> str:
    cells = row.css("td")
    if not cells:
        return ""
    for anchor in cells[0].css("a[href]"):
        href = (anchor.attributes.get("href") or "").strip()
        if not href:
            continue
        absolute = urljoin(page_url, href)
        if is_detail_url(absolute):
            return absolute
    return ""


@register(SOURCE_KEY)
class InternationalGcFundingConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        from app.connectors.common import fetch_httpx_text

        try:
            final_url, html, content_type = await fetch_httpx_text(
                self.base_url,
                fallback_content_type="text/html",
                timeout_seconds=45,
                retries=1,
                playwright_fallback=False,
            )
        except Exception as exc:
            logger.warning("international_gc_fetch_failed", url=self.base_url, error=str(exc))
            return RawSourceResult(
                source_key=self.source_key,
                url=self.base_url,
                content="",
                content_type="text/html",
                metadata={"fetch_error": str(exc)},
            )
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=html,
            content_type=content_type,
        )

    def parse_html(self, html: str, page_url: str) -> list[OpportunityCandidate]:
        """Offline, testable parse of the "Current and upcoming" table only."""
        tree = HTMLParser(html)
        current_table = next(
            (table for table in tree.css("table") if _is_current_table(table)),
            None,
        )
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, datetime | None] = {}
        seen: set[str] = set()
        if current_table is not None:
            for row in current_table.css("tbody tr"):
                official_url = _row_link(row, page_url)
                if not official_url or official_url in seen:
                    continue
                title = _cell(row, 0)
                if len(title) < 8:
                    continue
                seen.add(official_url)
                status = _cell(row, 1)
                closing = _cell(row, 2)
                focus = _cell(row, 3)
                eligibility = _cell(row, 4)
                close_date = parse_closing_date(closing)
                authoritative[official_url] = close_date
                summary = " · ".join(part for part in (status, closing, focus, eligibility) if part)
                candidates.append(
                    OpportunityCandidate(
                        title=title[:180],
                        entity=ENTITY,
                        country=COUNTRY,
                        official_url=official_url,
                        language="en",
                        summary=summary[:700] or title,
                        categories=list(CATEGORIES),
                        topics=[SOURCE_KEY],
                        raw_text=f"{title}. {summary}"[:2500],
                        confidence_score=0.75,
                        close_date=close_date,
                        external_id=urlparse(official_url)
                        .path.rsplit("/", 1)[-1]
                        .removesuffix(".aspx"),
                    )
                )
                if len(candidates) >= MAX_CANDIDATES:
                    break
        filled = thin_fill_candidates(candidates)
        restored: list[OpportunityCandidate] = []
        for candidate in filled:
            close_date = authoritative.get(candidate.official_url)
            # `thin_fill` reads every date in the row text (the geographic focus
            # and the eligibility notes quote countries and years). Only the
            # "Application closing date" cell decides, and the table publishes
            # no opening date at all.
            candidate.open_date = None
            candidate.close_date = close_date
            restored.append(mark_close_unknown(candidate) if close_date is None else candidate)
        if not restored:
            logger.warning("international_gc_no_candidates", url=page_url)
        return restored

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_html(raw.content, raw.url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not a Global Affairs Canada sheet")
        return ValidationResult(ok=True)
