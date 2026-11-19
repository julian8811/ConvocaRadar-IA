"""Turismo de España — convocatorias de la Secretaría de Estado de Turismo.

Fuente del documento: ``https://turismo.gob.es``. Medido en vivo (2026-11-18):
``turismo.gob.es`` **no publica el listado de convocatorias**. Su home en inglés
(22.505 bytes) es un portal de enlaces y su página de ayudas
(``/es-es/servicios/paginas/ayudas_sector_hotelero.aspx``) es prosa sobre
programas antiguos (Pareer, PIMA SOL), **0 fechas**. Todos los enlaces de ayudas
de ``turismo.gob.es`` apuntan al **Portal de Ayudas del propio ministerio**
(``www.mintur.gob.es/PortalAyudas``), que es el host autoritativo de las
convocatorias del Ministerio de Industria y Turismo (mismo ministerio, no un
tercero). Por eso el ``base_url`` de esta fuente es la página de convocatorias de
ese portal, con el centro gestor filtrado a "Secretaría de Estado de Turismo".

Medición en vivo (2026-11-18)
-----------------------------
* **Transporte**: HTML plano (SharePoint, 25.450 bytes de listado). Sin
  navegador: la lista se sirve completa en el HTML (10 items).
* **robots.txt** (``www.mintur.gob.es``): ``200 text/plain`` (3.984 bytes):
  ``User-agent: *`` + ``Crawl-delay: 30`` con ``Disallow`` de ``/Lists/``,
  ``/SiteAssets/``, ``/_Layouts/`` y cuatro páginas de empleo.
  ``/PortalAyudas/`` está permitido, pero el ``Crawl-delay`` obliga a acotar el
  número de fichas por corrida (ver ``MAX_DETAIL_FETCHES``).
* **Selectores medidos**: ``div.resultados-ayudas li`` = **49** nodos, de los
  cuales 10 son items de convocatoria (``h2.titulo a[href]``) y 39 son el menú
  de ordenación y los enlaces sociales de cada item → ruido y convocatoria
  **sí** comparten el ``li``, así que el filtro es el ``h2.titulo``, no el ``li``.
  De los 10 items, **1** declara centro gestor "Secretaría de Estado de Turismo"
  y los otros 9 son de Industria / SEPIDES (fuera del alcance de esta fuente).
* **Fechas**: el listado sólo publica ``Fecha de publicación`` (fecha de
  publicación, **no** de cierre). El cierre real vive en la ficha:
  ``aside .lista-gestion dl.datos-ayuda`` → ``Plazo entrega solicitudes`` =
  ``Desde 05/08/2026 hasta 30/09/2026`` → ``open_date`` 2026-08-05 y
  ``close_date`` 2026-09-30. Medido: **1 de 1** ficha con cierre (y ya vencida,
  así que la política de vigencia no la persiste hoy).

Fechas autoritativas: sólo la ficha decide apertura y cierre. Se restauran
**después** de ``thin_fill_candidates``, que si no tomaría la fecha de
publicación del listado como cierre.
"""

from __future__ import annotations

import asyncio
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

SOURCE_KEY = "turismo-espana"
BASE_URL = "https://www.mintur.gob.es/PortalAyudas/Paginas/convocatorias-ayudas.aspx"
ENTITY = "Ministerio de Industria y Turismo — Secretaría de Estado de Turismo (España)"
COUNTRY = "Spain"
REGION = "Europe"
ALLOWED_DOMAINS = ("www.mintur.gob.es", "mintur.gob.es")
CATEGORIES = ["convocatorias", "turismo", "spain"]

#: Centro gestor que define el alcance de esta fuente (medido: 1 de 10 items).
GESTOR = "Secretaría de Estado de Turismo"
#: Item de convocatoria dentro del listado.
CARD_SELECTOR = "div.resultados-ayudas li"
#: Ficha de convocatoria: ``/PortalAyudas/<Programa>``.
DETAIL_PATH_RE = re.compile(r"^/PortalAyudas/[A-Za-z0-9_-]+/?$")
CLOSE_LABEL = "plazo entrega solicitudes"
PUBLISHED_LABEL = "fecha de publicación"

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown — la ficha del Portal de Ayudas no "
    "publica 'Plazo entrega solicitudes'; verificar el plazo en la ficha oficial]"
)

#: robots.txt de ``www.mintur.gob.es`` pide ``Crawl-delay: 30``: se acota el
#: número de fichas por corrida (hoy el filtro deja 1 sola convocatoria).
MAX_DETAIL_FETCHES = 5
DETAIL_BUDGET_SECONDS = 60.0
MAX_CANDIDATES = 20
LISTING_TIMEOUT_SECONDS = 30
DETAIL_TIMEOUT_SECONDS = 20


def is_detail_url(url: str) -> bool:
    """True cuando *url* es una ficha ``/PortalAyudas/<Programa>`` del portal."""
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


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Marca explícita de cierre desconocido — nunca una fecha inventada."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"[:700]
    return candidate


def parse_window(text: str | None) -> tuple[datetime | None, datetime | None]:
    """``(open_date, close_date)`` del par ``Desde … hasta …`` de la ficha."""
    if not text:
        return None, None
    return extract_open_date(text), extract_close_date(text)


def _definition_pairs(node) -> dict[str, str]:
    """Pares ``dt``/``dd`` de ``dl.datos-ayuda``, con la clave en minúsculas."""
    pairs: dict[str, str] = {}
    if node is None:
        return pairs
    current: str | None = None
    for child in node.css("dt, dd"):
        text = clean_text(child.text())
        if child.tag == "dt":
            current = text.rstrip(":").strip().lower()
        elif current and text:
            pairs.setdefault(current, text)
            current = None
    return pairs


@register(SOURCE_KEY)
class TurismoEspanaConnector:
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
            timeout_seconds=LISTING_TIMEOUT_SECONDS,
            retries=1,
        )
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=content,
            content_type=content_type,
        )

    def parse_listing_html(self, html: str, page_url: str) -> list[OpportunityCandidate]:
        """Parse sincrónico del listado (sin red y sin fechas de cierre)."""
        tree = HTMLParser(html or "")
        candidates: list[OpportunityCandidate] = []
        seen: set[str] = set()
        for item in tree.css(CARD_SELECTOR):
            anchor = item.css_first("h2.titulo a[href]")
            if anchor is None:
                # Menú de ordenación / enlaces sociales del propio item.
                continue
            gestor_node = item.css_first("div.columna-left span.tag")
            gestor = clean_text(gestor_node.text()) if gestor_node is not None else ""
            if GESTOR.lower() not in gestor.lower():
                # Convocatoria de Industria / SEPIDES: fuera del alcance.
                continue
            href = (anchor.attributes.get("href") or "").strip()
            if not href or href.startswith(("#", "mailto:", "javascript:")):
                continue
            link = urljoin(page_url, href)
            if not is_detail_url(link):
                continue
            title = clean_text(anchor.text())
            if len(title) < 8:
                continue
            official_url = canonical_url(link)
            if official_url in seen:
                continue
            seen.add(official_url)

            status_node = item.css_first("div.columna-right span")
            status = clean_text(status_node.text()) if status_node is not None else ""
            published = _definition_pairs(item).get(PUBLISHED_LABEL, "")
            if not published:
                fecha_node = item.css_first("span.fecha")
                published = clean_text(fecha_node.text()) if fecha_node is not None else ""

            summary_bits = [bit for bit in (gestor, status, published) if bit]
            candidate = OpportunityCandidate(
                title=title[:180],
                entity=ENTITY,
                country=COUNTRY,
                region=REGION,
                official_url=official_url,
                language="es",
                summary=" · ".join(summary_bits)[:700] or title,
                categories=list(CATEGORIES),
                topics=[SOURCE_KEY, *([status] if status else [])],
                raw_text=clean_text(item.text())[:2500] or title,
                confidence_score=0.8,
                application_url=official_url,
                external_id=slug_of(official_url),
            )
            candidates.append(candidate)
            if len(candidates) >= MAX_CANDIDATES:
                break
        return candidates

    def parse_detail_html(
        self, html: str, page_url: str
    ) -> tuple[datetime | None, datetime | None] | None:
        """``(open_date, close_date)`` de la ficha; ``None`` si no hay plazo."""
        tree = HTMLParser(html or "")
        for node in tree.css(".lista-gestion dl.datos-ayuda"):
            pairs = _definition_pairs(node)
            raw = pairs.get(CLOSE_LABEL, "")
            if not raw:
                continue
            open_date, close_date = parse_window(raw)
            if open_date is not None or close_date is not None:
                return open_date, close_date
            return None
        return None

    async def _detail_dates(
        self, urls: list[str]
    ) -> dict[str, tuple[datetime | None, datetime | None]]:
        """Fetch acotado y secuencial de fichas. Un fallo degrada a "sin fechas"."""
        if not urls:
            return {}
        results: dict[str, tuple[datetime | None, datetime | None]] = {}

        async def run() -> None:
            for url in urls:
                try:
                    _, html, _ = await fetch_httpx_text(
                        url,
                        fallback_content_type="text/html",
                        timeout_seconds=DETAIL_TIMEOUT_SECONDS,
                        retries=0,
                        playwright_fallback=False,
                    )
                except Exception as exc:  # red/politeness → se omite la ficha
                    logger.warning("turismo_espana_detail_failed", url=url, error=str(exc))
                    continue
                parsed = self.parse_detail_html(html, url)
                if parsed is not None:
                    results[url] = parsed

        try:
            await asyncio.wait_for(run(), timeout=DETAIL_BUDGET_SECONDS)
        except Exception as exc:
            logger.warning(
                "turismo_espana_detail_budget_exhausted",
                urls=len(urls),
                fetched=len(results),
                error=str(exc),
            )
        return results

    def _restore(
        self,
        candidates: list[OpportunityCandidate],
        dates: dict[str, tuple[datetime | None, datetime | None]],
    ) -> list[OpportunityCandidate]:
        """Restaura apertura/cierre autoritativos después de ``thin_fill``."""
        restored: list[OpportunityCandidate] = []
        for candidate in candidates:
            window = dates.get(candidate.official_url)
            if window is None:
                candidate.open_date = None
                candidate.close_date = None
                restored.append(mark_close_unknown(candidate))
                continue
            open_date, close_date = window
            candidate.open_date = open_date
            candidate.close_date = close_date
            restored.append(candidate if close_date else mark_close_unknown(candidate))
        return restored

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        if not raw.content:
            return []
        listing = self.parse_listing_html(raw.content, raw.url or self.base_url)
        if not listing:
            return []
        urls = [cand.official_url for cand in listing[:MAX_DETAIL_FETCHES]]
        dates = await self._detail_dates(urls)
        filled = thin_fill_candidates(listing)
        return self._restore(filled, dates)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not a Portal de Ayudas convocatoria")
        return ValidationResult(ok=True)
