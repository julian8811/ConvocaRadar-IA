"""EEN (Enterprise Europe Network) partnering opportunities connector.

Fuente: ``https://een.ec.europa.eu/partnering-opportunities`` — listado Drupal
renderizado en HTML (verificado en vivo el 2026-11-17: 190 KB, 10
``article.ecl-card``, 585 páginas de paginación ``?page=N``).

Descubrimiento de transporte (antes de escribir selectores)
-----------------------------------------------------------
``/rss.xml`` del sitio responde ``200`` pero es el feed corporativo
(blog + success stories, último item de 2022), **no** las oportunidades;
``/partnering-opportunities/rss.xml`` y ``/partnering-opportunities/feed``
responden ``404``; ``?_format=json`` responde ``406`` ("only supports the HTML
format"). No hay API JSON ni feed de partnering: la fuente es HTML plano, sin
navegador.

Estructura verificada (por tarjeta, no por texto)
-------------------------------------------------
``article.ecl-card`` → ``.ecl-content-block__primary-meta-item`` (tipo de
perfil + referencia POD), ``.ecl-content-block__title a[href]`` (título +
ficha), ``.ecl-content-block__description`` (resumen),
``.ecl-content-block__secondary-meta-item`` (antigüedad relativa y país) y
``dl.ecl-description-list`` (``dt``/``dd`` de "Type of partnership", keywords).

Fechas — límite medido del origen
---------------------------------
El listado **no** publica fecha: sólo antigüedad relativa ("1 hour ago"), que
no es una fecha parseable. La única fecha del origen está en la ficha, en el
par ``dt``/``dd`` "Term of Validity" (``17 November 2026 - 17 November 2027``),
y es una ventana de validez del perfil, no un deadline de convocatoria. Por eso:

* ``parse_listing_html`` deja ``close_date=None`` + marca
  ``close-date-unknown`` (nunca una fecha inventada);
* ``parse`` enriquece como máximo ``MAX_DETAIL_FETCHES`` fichas (una página de
  listado) con una concurrencia acotada y un presupuesto global; si no hay
  red, tarda demasiado o la ficha no trae la ventana, el candidato queda igual
  de marcado. El summary declara el dato como "Term of validity" para que no se
  lea como deadline.

El enriquecimiento vive aquí y no en el runner porque
``extract_page_fields`` toma el texto de ``<body>`` (55 KB) y
``extract_close_date`` corta a 3.000 caracteres: la "Term of Validity" queda
fuera de la ventana y el enriquecimiento genérico devuelve ``None`` (medido).

Política: ``robots.txt`` es legible (``200 text/plain``, Drupal por defecto: sólo
``/core/``, ``/profiles/`` y READMEs) y no prohíbe ``/partnering-opportunities``.
En una segunda sonda el CDN (CloudFront) respondió ``403 Request blocked`` al
mismo ``robots.txt``: la política es legible pero el CDN bloquea de forma
intermitente. Presupuesto: 1 petición de listado + hasta 10 fichas por corrida,
cadencia diaria.
"""

from __future__ import annotations

import asyncio
import re
from datetime import date, datetime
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

SOURCE_KEY = "een-partnering"
BASE_URL = "https://een.ec.europa.eu/partnering-opportunities"
ENTITY = "Enterprise Europe Network (EEN)"
COUNTRY = "European Union"
REGION = "Europe"
ALLOWED_DOMAINS = ("een.ec.europa.eu",)
CATEGORIES = ["partnering", "internationalisation", "european-union"]

# Ficha de partnering opportunity dentro del listado.
DETAIL_PATH_RE = re.compile(r"^/partnering-opportunities/[^/?#]+/?$")

# Presupuesto de enriquecimiento: una página de listado (10 tarjetas).
# Sequential a propósito: el presupuesto por dominio de ``fetch_httpx_text``
# permite 2 peticiones concurrentes a ``een.ec.europa.eu`` (fallback del
# DomainBudgetManager), así que un ``gather`` con más concurrencia se lleva
# "Domain budget exhausted" en la mayoría de las fichas (medido: 2 de 10
# enriquecidas). En serie cada petición obtiene su slot y el costo total
# (~13s para 10 fichas) cabe en DETAIL_BUDGET_SECONDS.
MAX_DETAIL_FETCHES = 10
DETAIL_BUDGET_SECONDS = 35.0
LISTING_TIMEOUT_SECONDS = 30
DETAIL_TIMEOUT_SECONDS = 15
MAX_CANDIDATES = 60

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = "[Cierre desconocido / close date unknown — el listado EEN no publica fecha]"
VALIDITY_NOTE = "Term of validity: {start} → {end} (ventana de validez del perfil EEN)"


def is_detail_url(url: str) -> bool:
    """True when *url* is an EEN partnering-opportunity detail page."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return bool(DETAIL_PATH_RE.match(parsed.path))


def canonical_url(url: str) -> str:
    """Drop query/fragment (the pager uses ``?page=N``) and normalise the slash."""
    parsed = urlparse(url)
    path = parsed.path.rstrip("/") + "/"
    return f"{parsed.scheme}://{parsed.netloc}{path}"


def slug_of(url: str) -> str:
    return urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit "unknown close date" mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    if "unknown" not in (candidate.summary or "").lower():
        candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


def _node_text(node) -> str:
    return clean_text(node.text()) if node is not None else ""


def _iso_date(value: datetime | date | None) -> str:
    """ISO date of a datetime/date value (the validity window is date-level)."""
    if value is None:
        return "?"
    if isinstance(value, datetime):
        return value.date().isoformat()
    return value.isoformat()


def _as_datetime(value: datetime | date | None) -> datetime | None:
    """Normalise a date to midnight so the candidate keeps its datetime type."""
    if value is None or isinstance(value, datetime):
        return value
    return datetime(value.year, value.month, value.day)


def _definition_pairs(node) -> dict[str, str]:
    """``dt``/``dd`` pairs of an ECL description list, keyed by the ``dt`` text."""
    pairs: dict[str, str] = {}
    if node is None:
        return pairs
    current: str | None = None
    for child in node.css("dt, dd"):
        text = _node_text(child)
        if child.tag == "dt":
            current = text.rstrip(":").strip().lower()
        elif current and text:
            pairs.setdefault(current, text)
            current = None
    return pairs


@register(SOURCE_KEY)
class EenPartneringConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = base_url or BASE_URL

    # ── fetch / parse ────────────────────────────────────────────────────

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
        """Sync, testable parse of the listing (no network, no dates)."""
        tree = HTMLParser(html or "")
        candidates: list[OpportunityCandidate] = []
        seen: set[str] = set()
        for card in tree.css("article.ecl-card"):
            anchor = card.css_first(".ecl-content-block__title a[href]")
            if anchor is None:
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

            meta = [
                _node_text(node) for node in card.css("li.ecl-content-block__primary-meta-item")
            ]
            meta = [value for value in meta if value]
            profile_type = meta[0] if meta else ""
            reference = next(
                (value for value in meta[1:] if re.search(r"\d", value) and " " not in value),
                "",
            )

            secondary = [
                _node_text(node) for node in card.css("li.ecl-content-block__secondary-meta-item")
            ]
            secondary = [value for value in secondary if value]
            # El primer metadato secundario es la antigüedad relativa
            # ("2 hours ago"); el país es el que no es una antigüedad.
            country = next(
                (value for value in secondary if "ago" not in value.lower()),
                COUNTRY,
            )

            pairs = _definition_pairs(card.css_first("dl.ecl-description-list"))
            partnership = pairs.get("type of partnership", "")

            description = _node_text(card.css_first(".ecl-content-block__description"))
            summary_bits = [part for part in (profile_type, partnership) if part]
            candidate = OpportunityCandidate(
                title=title[:180],
                entity=ENTITY,
                country=country[:80] or COUNTRY,
                region=REGION,
                official_url=official_url,
                summary=description[:700] or " — ".join(summary_bits)[:700] or title,
                categories=list(CATEGORIES),
                topics=[SOURCE_KEY, *([partnership] if partnership else [])],
                raw_text=clean_text(card.text())[:2500] or title,
                confidence_score=0.65,
                application_url=official_url,
                external_id=reference or slug_of(official_url),
            )
            candidates.append(candidate)
            if len(candidates) >= MAX_CANDIDATES:
                break

        filled = thin_fill_candidates(candidates)
        # El listado no publica cierre: la marca es explícita y nunca se omite.
        return [mark_close_unknown(cand) for cand in filled]

    def parse_detail_html(
        self, html: str, page_url: str
    ) -> tuple[datetime | None, datetime | None]:
        """Read the ``Term of Validity`` window of a detail page.

        Returns ``(open_date, close_date)``; any side the page does not publish
        is ``None`` (no inference from publication age).
        """
        tree = HTMLParser(html or "")
        for node in tree.css("dl.ecl-description-list"):
            pairs = _definition_pairs(node)
            raw = pairs.get("term of validity", "")
            if not raw:
                continue
            open_date = extract_open_date(raw)
            close_date = extract_close_date(raw)
            if open_date or close_date:
                return open_date, close_date
        return None, None

    def apply_detail_dates(
        self,
        candidate: OpportunityCandidate,
        dates: tuple[datetime | date | None, datetime | date | None],
    ) -> OpportunityCandidate:
        """Merge the validity window; a missing date keeps the unknown mark."""
        open_date, close_date = dates
        if open_date is None and close_date is None:
            return candidate
        note = VALIDITY_NOTE.format(
            start=_iso_date(open_date),
            end=_iso_date(close_date),
        )
        summary = candidate.summary or candidate.title
        if UNKNOWN_CLOSE_NOTE in summary:
            summary = summary.replace(UNKNOWN_CLOSE_NOTE, "").strip()
        topics = [topic for topic in (candidate.topics or []) if topic != CLOSE_DATE_UNKNOWN_TOPIC]
        candidate.summary = f"{note} {summary}"[:700]
        candidate.topics = topics
        if open_date is not None and candidate.open_date is None:
            candidate.open_date = _as_datetime(open_date)
        if close_date is not None:
            candidate.close_date = _as_datetime(close_date)
        elif CLOSE_DATE_UNKNOWN_TOPIC not in candidate.topics:
            candidate.topics = [*candidate.topics, CLOSE_DATE_UNKNOWN_TOPIC]
        return candidate

    async def _detail_dates(
        self, urls: list[str]
    ) -> dict[str, tuple[datetime | None, datetime | None]]:
        """Bounded, sequential detail fetch. Failures degrade to "no dates"."""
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
                except Exception as exc:  # network/politeness failure → skip
                    logger.warning("een_partnering_detail_failed", url=url, error=str(exc))
                    continue
                results[url] = self.parse_detail_html(html, url)

        try:
            await asyncio.wait_for(run(), timeout=DETAIL_BUDGET_SECONDS)
        except Exception as exc:  # budget guard: timeout on the whole batch
            logger.warning(
                "een_partnering_detail_budget_exhausted",
                urls=len(urls),
                fetched=len(results),
                error=str(exc),
            )
        return results

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        candidates = self.parse_listing_html(raw.content, raw.url)
        if not candidates:
            return candidates
        urls = [cand.official_url for cand in candidates[:MAX_DETAIL_FETCHES]]
        dates = await self._detail_dates(urls)
        if not dates:
            return candidates
        enriched: list[OpportunityCandidate] = []
        for cand in candidates:
            resolved = dates.get(cand.official_url)
            enriched.append(self.apply_detail_dates(cand, resolved) if resolved else cand)
        with_date = sum(1 for cand in enriched if cand.close_date is not None)
        logger.info(
            "een_partnering_parsed",
            candidates=len(enriched),
            details_fetched=len(dates),
            with_close_date=with_date,
        )
        return enriched

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(
                ok=False, reason="URL is not an EEN partnering-opportunity page"
            )
        return ValidationResult(ok=True)
