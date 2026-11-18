"""Vetenskapsrådet (VR) — Swedish Research Council.

Fuente: fichas de convocatoria bajo
``https://www.vr.se/soka-finansiering/utlysningar/<aaaa-mm-dd-slug>.html``.
Cada ficha publica un bloque de estado legible por máquina::

    <div class="vr-vignette">
      <p class="vignette">Öppen utlysning</p>
      <p class="vignetteTag"> 27 oktober - 21 januari 2027 </p>
    </div>

``vignette`` es el estado (``Öppen`` / ``Kommande`` / ``Stängd``) y
``vignetteTag`` la ventana de solicitud: apertura y cierre en el mismo texto.

Transporte (verificado en vivo, 2026-11-17). El **listado no es HTML**: tanto
``/soka-finansiering/utlysningar-och-beslut.html`` como su versión inglesa
sirven un portlet de script Sitevision que pinta la lista desde JS (sólo hay un
``<script id="config">`` con ``{"baseTypes": {"callsOpen": true, …}}``). Se
probó el ``sitemapindex.xml`` y funciona: ``sitemap1.xml.gz`` (200,
``application/x-gzip``, 335 KB) lista las 10.341 URLs del sitio, 62 de ellas
fichas de convocatoria con año 2026/2027 en el slug y ``lastmod``. El conector
usa ese índice y pide como máximo ``MAX_DETAIL_PAGES`` fichas, las de
``lastmod`` más reciente, que es donde el sitio publica el ciclo en curso
(medido: las 3 fichas más recientes eran convocatorias abiertas con cierre
2027).

``robots.txt`` legible (200, 582 bytes): ``Disallow`` de
``/imagedescription.action2``, ``/checkoutimages.action2``,
``/mybookmarks/…``, ``/*.html.printable``, ``/*?contactPage=*``,
``/*?sv.state=*``, ``/*?profiling=*``, ``/*;jsessionid=*`` y similares; las
fichas de convocatoria y el sitemap no están cubiertos. Con ``MAX_DETAIL_PAGES``
la corrida queda en 1 + 1 + 12 peticiones, muy por debajo de la ráfaga que
dispara WAFs en otros sitios.

Fechas: de ``vignetteTag`` el primer extremo es la apertura y el último el
cierre. ``extract_close_date``/``extract_open_date`` reciben el día ya
normalizado (los meses suecos se traducen a número ISO; el año del extremo
izquierdo se deduce del derecho cuando el rango cruza el año). Las fichas
``Stängd utlysning`` no producen candidato, y una ficha sin ``vignetteTag`` sale
con ``close_date=None`` y la marca ``close-date-unknown`` — nunca con
``Bidragsperioden startar`` (inicio del proyecto) como cierre.
"""

from __future__ import annotations

import gzip
import re
import xml.etree.ElementTree as ElementTree
from datetime import UTC, datetime
from urllib.parse import urlparse

import httpx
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

SOURCE_KEY = "vr-sweden"
BASE_URL = "https://www.vr.se/soka-finansiering/utlysningar-och-beslut.html"
SITEMAP_INDEX_URL = "https://www.vr.se/sitemapindex.xml"
ENTITY = "Vetenskapsrådet (Swedish Research Council)"
COUNTRY = "Sweden"
ALLOWED_DOMAINS = ("vr.se", "www.vr.se")
CATEGORIES = ["grants", "research", "sweden"]

# Ficha de convocatoria: /soka-finansiering/utlysningar/<aaaa-mm-dd-slug>.html.
DETAIL_PATH_RE = re.compile(r"^/soka-finansiering/utlysningar/[^/]+\.html$")
CALL_URL_MARKER = "/soka-finansiering/utlysningar/"
_SLUG_YEAR_RE = re.compile(r"/utlysningar/(\d{4})-\d{2}-\d{2}-")

# Estado que el sitio declara cerrado: no produce candidato.
CLOSED_STATUS_MARKER = "stängd"

# Presupuesto de la corrida: 1 índice + 1 sitemap + N fichas.
MAX_DETAIL_PAGES = 12
# Ventana de años del slug que se considera "ciclo vivo".
YEAR_BACK = 1
YEAR_FORWARD = 1

SWEDISH_MONTHS: dict[str, int] = {
    "januari": 1,
    "februari": 2,
    "mars": 3,
    "april": 4,
    "maj": 5,
    "juni": 6,
    "juli": 7,
    "augusti": 8,
    "september": 9,
    "oktober": 10,
    "november": 11,
    "december": 12,
}
_SV_DATE_RE = re.compile(
    r"(\d{1,2})\s+(januari|februari|mars|april|maj|juni|juli|augusti|september|oktober"
    r"|november|december)(?:\s+(\d{4}))?"
)

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown -- la ficha no publica ventana de "
    "solicitud; verificar en la ficha oficial]"
)

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


def is_detail_url(url: str) -> bool:
    """True when *url* is a VR call sheet under /soka-finansiering/utlysningar/."""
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
    return urlparse(url).path.rstrip("/").rsplit("/", 1)[-1].removesuffix(".html")


def swedish_dates(text: str) -> list[tuple[str, int, int | None]]:
    """Return ``(day, month, year|None)`` triples found in *text*."""
    found: list[tuple[str, int, int | None]] = []
    for match in _SV_DATE_RE.finditer(clean_text(text)):
        month = SWEDISH_MONTHS.get(match.group(2).lower())
        if month is None:
            continue
        year = int(match.group(3)) if match.group(3) else None
        found.append((match.group(1), month, year))
    return found


def window_dates(text: str) -> tuple[datetime | None, datetime | None]:
    """Parse a ``vignetteTag`` window into ``(open_date, close_date)``.

    El texto es "27 oktober - 21 januari 2027": el año puede venir sólo en el
    extremo derecho. Cuando el rango cruza el año (mes izquierdo > mes derecho)
    el año izquierdo es el anterior; sin año a la derecha no hay fecha, porque
    adivinarlo sería inventar el dato.
    """
    parts = [part for part in re.split(r"\s*[–-]\s*", clean_text(text)) if part]
    if len(parts) < 2:
        # Un extremo suelto no dice si es apertura o cierre: mejor None que adivinar.
        return None, None
    left = swedish_dates(parts[0])
    right = swedish_dates(parts[-1])
    if not left:
        return None, None
    left_day, left_month, left_year = left[-1]
    close_year: int | None = None
    close_day: str | None = None
    close_month: int | None = None
    if right:
        close_day, close_month, close_year = right[-1]
    if close_year is None and close_month is not None:
        return None, None
    if left_year is None and close_year is not None:
        left_year = close_year - 1 if left_month > (close_month or left_month) else close_year
    open_day = f"{left_year:04d}-{left_month:02d}-{int(left_day):02d}" if left_year else None
    close_iso = (
        f"{close_year:04d}-{close_month:02d}-{int(close_day):02d}"
        if (close_year and close_month and close_day)
        else None
    )
    open_date = extract_open_date(f"Opening date: {open_day}") if open_day else None
    close_date = extract_close_date(f"Deadline: {close_iso}") if close_iso else None
    return open_date, close_date


def vignette(html: str) -> tuple[str, str]:
    """Return ``(status_text, window_text)`` of the sheet header."""
    tree = HTMLParser(html)
    status_node = tree.css_first("p.vignette")
    tag_node = tree.css_first("p.vignetteTag")
    status = clean_text(status_node.text()) if status_node is not None else ""
    window = clean_text(tag_node.text()) if tag_node is not None else ""
    return status, window


def page_text(html: str) -> str:
    """Visible text of the sheet, used as ``raw_text`` for later enrichment."""
    tree = HTMLParser(html)
    for node in tree.css("script, style"):
        node.decompose()
    root = tree.body or tree.root
    if root is None:
        return ""
    return clean_text(root.text(separator=" "))


def page_title(html: str) -> str:
    tree = HTMLParser(html)
    heading = tree.css_first("h1")
    if heading is not None:
        title = clean_text(heading.text())
        if title:
            return title
    title_node = tree.css_first("title")
    return clean_text(title_node.text()).rsplit(" - ", 1)[0] if title_node is not None else ""


def sitemap_entries(xml_text: str) -> list[tuple[str, str]]:
    """Return ``(url, lastmod)`` of every ``<url>`` of a sitemap document."""
    try:
        root = ElementTree.fromstring(xml_text)
    except ElementTree.ParseError as exc:
        logger.warning("vr_sitemap_parse_failed", error=str(exc))
        return []
    entries: list[tuple[str, str]] = []
    for node in root.findall(".//{*}url"):
        loc = node.findtext("{*}loc") or ""
        lastmod = node.findtext("{*}lastmod") or ""
        if loc.strip():
            entries.append((loc.strip(), lastmod.strip()))
    return entries


def sitemap_locations(xml_text: str) -> list[str]:
    """Return the ``<loc>`` values of a sitemap *index* document."""
    try:
        root = ElementTree.fromstring(xml_text)
    except ElementTree.ParseError as exc:
        logger.warning("vr_sitemap_index_parse_failed", error=str(exc))
        return []
    return [
        (node.text or "").strip()
        for node in root.findall(".//{*}sitemap/{*}loc")
        if (node.text or "").strip()
    ]


def select_call_urls(
    sitemap_text: str,
    now: datetime | None = None,
    limit: int = MAX_DETAIL_PAGES,
) -> list[str]:
    """Pick the most recently modified call sheets of the live cycle.

    Filtra por path de ficha y por año del slug (``YEAR_BACK``/``YEAR_FORWARD``
    alrededor del año actual) y ordena por ``lastmod`` descendente: el índice
    del sitio arrastra más de 10.000 URLs históricas y pedir todas está fuera de
    presupuesto.
    """
    reference = now or datetime.now(UTC).replace(tzinfo=None)
    rows: list[tuple[str, str]] = []
    for url, lastmod in sitemap_entries(sitemap_text):
        if CALL_URL_MARKER not in url or not is_detail_url(url):
            continue
        match = _SLUG_YEAR_RE.search(url)
        if not match:
            continue
        year = int(match.group(1))
        if not (reference.year - YEAR_BACK <= year <= reference.year + YEAR_FORWARD):
            continue
        rows.append((lastmod, url))
    rows.sort(reverse=True)
    return [url for _, url in rows[:limit]]


async def fetch_sitemap_text(url: str) -> str:
    """Fetch a (possibly gzipped) sitemap document as text.

    ``sitemap1.xml.gz`` se sirve como ``application/x-gzip`` sin
    ``Content-Encoding``, así que el cliente HTTP no lo descomprime solo: se pide
    el cuerpo en bytes y se descomprime aquí.
    """
    async with httpx.AsyncClient(
        timeout=60,
        follow_redirects=True,
        headers={"User-Agent": BROWSER_UA},
    ) as client:
        response = await client.get(url)
        response.raise_for_status()
        payload = response.content
    if payload[:2] == b"\x1f\x8b":
        payload = gzip.decompress(payload)
    return payload.decode("utf-8", errors="replace")


@register(SOURCE_KEY)
class VrSwedenConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        # The listing is a JS portlet, so discovery goes through the sitemap.
        sitemap_text = ""
        try:
            index_text = await fetch_sitemap_text(SITEMAP_INDEX_URL)
            locations = sitemap_locations(index_text)
            if locations:
                sitemap_text = await fetch_sitemap_text(locations[-1])
        except Exception as exc:
            logger.warning("vr_sitemap_failed", error=str(exc))
        pages: dict[str, str] = {}
        for url in select_call_urls(sitemap_text):
            try:
                _, html, _ = await fetch_httpx_text(
                    url,
                    headers={"User-Agent": BROWSER_UA},
                    fallback_content_type="text/html",
                    timeout_seconds=25,
                    retries=1,
                    playwright_fallback=False,
                )
            except Exception as exc:  # one dead sheet never sinks the run
                logger.warning("vr_sheet_failed", url=url, error=str(exc))
                continue
            pages[url] = html
        return RawSourceResult(
            source_key=self.source_key,
            url=self.base_url,
            content=sitemap_text,
            content_type="application/xml",
            metadata={"detail_pages": pages},
        )

    def parse_pages(
        self,
        pages: dict[str, str],
        now: datetime | None = None,
    ) -> list[OpportunityCandidate]:
        """Offline, testable parse of the call sheets reached from the sitemap."""
        reference = now or datetime.now(UTC).replace(tzinfo=None)
        _ = reference  # el corte temporal ya se aplicó al elegir las URLs
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, tuple[datetime | None, datetime | None]] = {}
        for url, html in pages.items():
            if not is_detail_url(url):
                continue
            status, window = vignette(html)
            if CLOSED_STATUS_MARKER in status.lower():
                continue
            title = page_title(html)
            if len(title) < 5:
                continue
            open_date, close_date = window_dates(window) if window else (None, None)
            body = page_text(html)[:700]
            summary = f"{status} · {window}".strip(" ·") or body
            authoritative[url] = (open_date, close_date)
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=ENTITY,
                    country=COUNTRY,
                    official_url=url,
                    summary=summary or title,
                    categories=list(CATEGORIES),
                    topics=[SOURCE_KEY],
                    raw_text=body[:2500] or summary[:2500] or title,
                    confidence_score=0.78,
                    open_date=open_date,
                    close_date=close_date,
                    external_id=slug_of(url),
                )
            )
        filled = thin_fill_candidates(candidates)
        restored: list[OpportunityCandidate] = []
        for candidate in filled:
            # `thin_fill` never decides a date this connector did not read from
            # its own vignette: a sheet without one stays None (+ mark).
            open_date, close_date = authoritative.get(candidate.official_url, (None, None))
            candidate.open_date = open_date
            candidate.close_date = close_date
            restored.append(mark_close_unknown(candidate) if close_date is None else candidate)
        return restored

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        pages = raw.metadata.get("detail_pages") if raw.metadata else None
        if isinstance(pages, dict) and pages:
            return self.parse_pages(
                {url: html for url, html in pages.items() if isinstance(html, str)}
            )
        return []

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not a VR call sheet")
        return ValidationResult(ok=True)
