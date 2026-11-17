"""TÜBİTAK — duyurular RSS + fichas, con normalización de fechas turcas.

Fuente: ``https://tubitak.gov.tr/tr/rss.xml`` — feed RSS 2.0 de *duyurular*
(anuncios) servido por el sitio, con ``title``, ``link``, ``pubDate`` y
``description`` por ítem. Los anuncios de convocatoria viven en
``/tr/duyuru/<slug>`` y publican el plazo dentro del bloque "Çağrı Takvimi"
(``… için Son Tarih: 27 Ocak 2027 (23.59, TSİ)``).

Transporte (verificado en vivo, 2026-11-17): el feed responde 200
(``application/rss+xml``, 72,9 KB, 10 ítems) y cada ficha 200 (~70 KB). Se probó
antes ``/rss.xml`` en la raíz: 200 pero es una página de redirección HTML a
``/tr/rss.xml`` — hay que seguir el redirect. ``/tr/duyurular`` responde 404 (el
listado no existe como página), así que el feed es la vía de descubrimiento.

``robots.txt`` legible (200, plantilla Drupal): prohíbe ``/core/``,
``/profiles/``, ``/search/``, ``/user/*`` y ``/index.php/…`` equivalentes;
``/tr/rss.xml`` y ``/tr/duyuru/`` no están cubiertos.

Fechas: ``extract_open_date`` sobre el ``pubDate`` (fecha de publicación) y
``extract_close_date`` sobre el plazo. Los meses turcos ("Ocak", "Mayıs"…) y las
etiquetas turcas de plazo ("Son Tarih", "Son Başvuru Tarihi"…) no están en el
vocabulario del extractor compartido, así que el conector **traduce el nombre del
mes a número ISO y la etiqueta a "Deadline"** antes de llamarlo: es normalización
determinista, no una fecha inventada. Si tras normalizar el extractor no
reconoce la fecha, el candidato sale con ``close_date=None`` y la marca
``close-date-unknown``.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ElementTree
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

SOURCE_KEY = "tubitak-turkey"
BASE_URL = "https://tubitak.gov.tr/tr/rss.xml"
ENTITY = "Türkiye Bilimsel ve Teknolojik Araştırma Kurumu (TÜBİTAK)"
COUNTRY = "Türkiye"
ALLOWED_DOMAINS = ("tubitak.gov.tr", "www.tubitak.gov.tr")
CATEGORIES = ["grants", "research", "turkey"]

# Ficha de anuncio: /tr/duyuru/<slug>. El feed, la home y los programas quedan
# fuera del path.
DETAIL_PATH_RE = re.compile(r"^/tr/duyuru/[^/?#]+/?$")

MAX_DETAIL_PAGES = 10
MAX_CANDIDATES = 20

# Meses turcos tal como aparecen en las fichas ("27 Ocak 2027", "10 Kas 2026").
TURKISH_MONTHS: dict[str, int] = {
    "ocak": 1,
    "şubat": 2,
    "subat": 2,
    "mart": 3,
    "nisan": 4,
    "mayıs": 5,
    "mayis": 5,
    "haziran": 6,
    "temmuz": 7,
    "ağustos": 8,
    "agustos": 8,
    "eylül": 9,
    "eylul": 9,
    "ekim": 10,
    "kasım": 11,
    "kasim": 11,
    "aralık": 12,
    "aralik": 12,
}
_TURKISH_DATE_RE = re.compile(r"\b(\d{1,2})\s+([A-Za-zÇĞİÖŞÜçğıöşü]{3,10})\s+(\d{4})\b")
# Etiquetas de plazo: "Son Tarih", "Son Tarihi", "Son Başvuru Tarihi",
# "başvuruların son tarihi", "başvuru bitiş tarihi".
_DEADLINE_LABEL_RE = re.compile(
    r"(?i)\b(son\s+başvuru\s+tarihi|son\s+tarihi|son\s+tarih|başvuru\s+bitiş\s+tarihi|"
    r"başvuruların\s+son\s+tarihi)\b\s*[:\-]?\s*",
)
# Ventana en la que buscamos el plazo dentro de la ficha: el bloque "Çağrı
# Takvimi" agrupa las fechas de todas las etapas.
_TIMELINE_HINT = "çağrı takvimi"

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown — el anuncio no publica un plazo "
    "reconocible; verificar en la ficha oficial]"
)


def is_detail_url(url: str) -> bool:
    """True when *url* is a TÜBİTAK announcement page under /tr/duyuru/."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return bool(DETAIL_PATH_RE.match(parsed.path))


def normalize_turkish_date(text: str) -> str:
    """Rewrite ``27 Ocak 2027`` as ``2027-01-27``; leave unknown months alone."""

    def replace(match: re.Match[str]) -> str:
        month = TURKISH_MONTHS.get(match.group(2).lower())
        if month is None:
            return match.group(0)
        return f"{match.group(3)}-{month:02d}-{int(match.group(1)):02d}"

    return _TURKISH_DATE_RE.sub(replace, text)


def deadline_segment(text: str) -> str:
    """Return the first deadline line of *text*, normalised for the extractor.

    The result is ``"Deadline: <ISO date>"`` so ``extract_close_date`` sees the
    label and value it already knows; an empty string means "not published".
    """
    value = clean_text(text)
    if not value:
        return ""
    hint = value.lower().find(_TIMELINE_HINT)
    scope = value[hint:] if hint >= 0 else value
    match = _DEADLINE_LABEL_RE.search(scope)
    if not match:
        return ""
    tail = normalize_turkish_date(scope[match.end() : match.end() + 120])
    iso = re.match(r"\s*(\d{4}-\d{2}-\d{2})", tail)
    if not iso:
        return ""
    return f"Deadline: {iso.group(1)}"


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit unknown-close mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


def slug_of(url: str) -> str:
    return urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]


def feed_items(xml_text: str) -> list[dict[str, str]]:
    """Return ``title/link/pubDate/description`` for every RSS ``<item>``."""
    try:
        root = ElementTree.fromstring(xml_text)
    except ElementTree.ParseError as exc:
        logger.warning("tubitak_feed_parse_failed", error=str(exc))
        return []
    items: list[dict[str, str]] = []
    for item in root.findall(".//item"):
        items.append(
            {
                "title": clean_text(item.findtext("title") or ""),
                "link": (item.findtext("link") or "").strip(),
                "pubDate": (item.findtext("pubDate") or "").strip(),
                "description": clean_text(item.findtext("description") or ""),
            }
        )
    return items


ENGLISH_MONTHS: tuple[str, ...] = (
    "jan",
    "feb",
    "mar",
    "apr",
    "may",
    "jun",
    "jul",
    "aug",
    "sep",
    "oct",
    "nov",
    "dec",
)
_RFC822_DAY_RE = re.compile(r"(\d{1,2})\s+([A-Za-z]{3})[a-z]*\s+(\d{4})")


def open_date_from_pubdate(value: str) -> datetime | None:
    """Publication date through the shared extractor.

    ``pubDate`` is RFC-822 (``Tue, 10 Nov 2026 13:21:56 +0000``) and its weekday
    prefix defeats the labelled patterns, so the date token is first rewritten as
    ISO and only then handed to ``extract_open_date``: the decision (and the year
    window guard) stays in the shared extractor.
    """
    if not value:
        return None
    match = _RFC822_DAY_RE.search(value)
    if match:
        month = ENGLISH_MONTHS.index(match.group(2).lower()[:3]) + 1
        iso = f"{match.group(3)}-{month:02d}-{int(match.group(1)):02d}"
        parsed = extract_open_date(f"Publication date: {iso}")
        if parsed is not None:
            return parsed
    return extract_open_date(f"Publication date: {value}")


def detail_text(html: str) -> str:
    """Visible text of an announcement page (script/style stripped)."""
    tree = HTMLParser(html)
    for node in tree.css("script, style"):
        node.decompose()
    body = tree.body
    root = tree.root
    if body is not None:
        return clean_text(body.text())
    if root is not None:
        return clean_text(root.text())
    return ""


@register(SOURCE_KEY)
class TubitakTurkeyConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        final_url, feed, content_type = await fetch_httpx_text(
            self.base_url,
            fallback_content_type="application/rss+xml",
            timeout_seconds=30,
            retries=2,
            playwright_fallback=False,
        )
        # Deadlines only exist on the announcement sheets, so they are fetched
        # here: fetch owns all network I/O and parse stays offline.
        detail_pages: dict[str, str] = {}
        for item in feed_items(feed)[:MAX_DETAIL_PAGES]:
            url = urljoin(final_url, item["link"])
            if not is_detail_url(url):
                continue
            try:
                _, detail_html, _ = await fetch_httpx_text(
                    url,
                    fallback_content_type="text/html",
                    timeout_seconds=20,
                    retries=1,
                    playwright_fallback=False,
                )
            except Exception as exc:  # one dead sheet never sinks the run
                logger.warning("tubitak_duyuru_detail_failed", url=url, error=str(exc))
                continue
            detail_pages[url] = detail_html
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=feed,
            content_type=content_type,
            metadata={"detail_pages": detail_pages},
        )

    def parse_feed(
        self,
        xml_text: str,
        page_url: str,
        detail_pages: dict[str, str] | None = None,
    ) -> list[OpportunityCandidate]:
        """Offline, testable parse of the RSS feed plus its detail sheets."""
        details = detail_pages or {}
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, tuple[datetime | None, datetime | None]] = {}
        for item in feed_items(xml_text)[:MAX_CANDIDATES]:
            official_url = urljoin(page_url, item["link"])
            if not is_detail_url(official_url):
                continue
            title = item["title"]
            if len(title) < 8:
                continue
            detail_html = details.get(official_url) or ""
            published = open_date_from_pubdate(item["pubDate"])
            close_date = None
            body = ""
            if detail_html:
                body = detail_text(detail_html)
                segment = deadline_segment(body)
                if segment:
                    close_date = extract_close_date(segment)
            summary = item["description"] or body[:400] or title
            authoritative[official_url] = (published, close_date)
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=ENTITY,
                    country=COUNTRY,
                    official_url=official_url,
                    summary=summary[:700],
                    categories=list(CATEGORIES),
                    topics=[SOURCE_KEY],
                    raw_text=(body or item["description"] or title)[:2500],
                    confidence_score=0.72,
                    open_date=published,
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
        return self.parse_feed(
            raw.content,
            raw.url,
            detail_pages if isinstance(detail_pages, dict) else None,
        )

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not a TÜBİTAK announcement")
        return ValidationResult(ok=True)
