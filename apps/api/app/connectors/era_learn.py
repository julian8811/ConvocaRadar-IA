"""ERA-LEARN — calendario de convocatorias conjuntas de las partenariados europeos.

Fuente: ``https://www.era-learn.eu/network-information/call-calendar``. Es el
calendario que el propio ERA-LEARN publica para las joint calls (el menú
``/network-information/jointcalls`` sólo enlaza a este calendario y a la
presentación del programa).

Medición en vivo (2026-11-18)
-----------------------------
* **Transporte**: HTML plano, 94.279 bytes, tabla renderizada en el servidor
  (Plone). Sin navegador ni API: una sola petición.
* **robots.txt**: ``200 text/plain`` (2.697 bytes): ``User-agent: *`` con
  ``Disallow:`` **vacío** (todo permitido para agentes genéricos; las
  restricciones son específicas de Googlebot y de bots de IA). ``Crawl-delay``
  no declarado.
* **Selectores medidos**: ``table tbody tr`` = **23** nodos; de ellos 3 son la
  barra de navegación del calendario (``Previous/Today/Next``), 1 la cabecera de
  meses y **21** filas con enlace de ficha
  (``td.ide-gantt__head a[href*="/network-information/networks/"]``). Es decir
  el selector de fila sí mezcla navegación con convocatorias: el filtro no es el
  ``tr`` sino la presencia del enlace de ficha, y el calendario no tiene otro
  ruido: **21 convocatorias, 0 de navegación** después del filtro.
* **Fechas**: la celda ``td.ide-gantt__bars`` publica, por hitos,
  ``Submission deadline: dd/mm/yyyy`` (y ``Evaluation end date``, que **no** es
  un cierre). **15 de 21** filas publican al menos un submission deadline; 6
  (p. ej. ``HORIZON-CL5-2027-05``) no publican ninguno y salen con
  ``close_date=None`` + marca ``close-date-unknown``.
* En las convocatorias de dos etapas hay dos submission deadlines
  (pre-propuesta y propuesta completa): se toma la **última** del run, que es el
  cierre efectivo. ``Evaluation end date`` nunca se usa como cierre.

Fechas autoritativas: sólo la etiqueta ``Submission deadline`` produce el
cierre, y el calendario no publica apertura (los meses son columnas, no fechas).
Se restauran **después** de ``thin_fill_candidates``, que si no tomaría la fecha
de fin de evaluación del propio calendario.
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

SOURCE_KEY = "era-learn"
BASE_URL = "https://www.era-learn.eu/network-information/call-calendar"
ENTITY = "ERA-LEARN — convocatorias conjuntas de partenariados europeos"
COUNTRY = "European Union"
REGION = "Europe"
ALLOWED_DOMAINS = ("www.era-learn.eu", "era-learn.eu")
CATEGORIES = ["research", "innovation", "convocatorias", "european-union"]

#: Fila del calendario (medido: 23 ``tr``, 21 con enlace de ficha).
ROW_SELECTOR = "table tbody tr"
#: Enlace de ficha de la convocatoria (lo que separa convocatoria de navegación).
DETAIL_LINK_SELECTOR = 'a[href*="/network-information/networks/"]'
DETAIL_PATH_RE = re.compile(r"^/network-information/networks/([^/]+)/([^/?#]+)/?$")
CLOSE_DATE_LABELS = ("Submission deadline",)

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown — la fila del calendario ERA-LEARN "
    "no publica 'Submission deadline'; verificar el plazo en la ficha oficial]"
)

MAX_CANDIDATES = 60
REQUEST_TIMEOUT_SECONDS = 30


def is_detail_url(url: str) -> bool:
    """True cuando *url* es una ficha ``/network-information/networks/<red>/<call>``."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return bool(DETAIL_PATH_RE.match(parsed.path))


def canonical_url(url: str) -> str:
    """Quita query/fragment y normaliza la barra final."""
    parsed = urlparse(url)
    path = parsed.path.rstrip("/") + "/"
    return f"{parsed.scheme}://{parsed.netloc}{path}"


def network_of(url: str) -> str:
    """Nombre de la red (primer segmento tras ``networks/``)."""
    match = DETAIL_PATH_RE.match(urlparse(url).path)
    return match.group(1) if match else ""


def slug_of(url: str) -> str:
    match = DETAIL_PATH_RE.match(urlparse(url).path)
    return match.group(2) if match else ""


def parse_deadline(text: str | None) -> datetime | None:
    """Cierre efectivo: el último ``Submission deadline`` del run de hitos."""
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
class EraLearnCallCalendarConnector:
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
        """Parse sincrónico y testeable del calendario (sin red)."""
        tree = HTMLParser(html or "")
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, datetime | None] = {}
        seen: set[str] = set()
        for row in tree.css(ROW_SELECTOR):
            anchor = row.css_first(DETAIL_LINK_SELECTOR)
            if anchor is None:
                # Barra de navegación del calendario y cabecera de meses.
                continue
            href = (anchor.attributes.get("href") or "").strip()
            if not href or href.startswith(("#", "mailto:", "javascript:")):
                continue
            link = urljoin(page_url, href)
            if not is_detail_url(link):
                continue
            title = clean_text(anchor.text())
            if len(title) < 5:
                continue
            official_url = canonical_url(link)
            if official_url in seen:
                continue
            seen.add(official_url)

            network_node = row.css_first("td.ide-gantt__head strong")
            network = clean_text(network_node.text()) if network_node is not None else ""
            bars_text = (
                clean_text(row.css("td.ide-gantt__bars")[0].text())
                if row.css("td.ide-gantt__bars")
                else clean_text(row.text())
            )
            close_date = parse_deadline(bars_text)
            authoritative[official_url] = close_date

            candidate = OpportunityCandidate(
                title=title[:180],
                entity=ENTITY,
                country=COUNTRY,
                region=REGION,
                official_url=official_url,
                language="en",
                summary=f"{network} — {bars_text}"[:700] if network else bars_text[:700] or title,
                categories=list(CATEGORIES),
                topics=[SOURCE_KEY, *([network] if network else [])],
                raw_text=clean_text(row.text())[:2500] or title,
                confidence_score=0.8,
                close_date=close_date,
                application_url=official_url,
                external_id=slug_of(official_url) or official_url,
            )
            candidates.append(candidate)
            if len(candidates) >= MAX_CANDIDATES:
                break

        filled = thin_fill_candidates(candidates)
        restored: list[OpportunityCandidate] = []
        for candidate in filled:
            # `thin_fill` tomaría la fecha de fin de evaluación de la propia
            # fila: sólo `Submission deadline` decide el cierre y el calendario
            # no publica apertura.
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
            return ValidationResult(ok=False, reason="URL is not an ERA-LEARN joint call")
        return ValidationResult(ok=True)
