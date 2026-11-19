"""EISMEA — Calls for proposals (European Innovation Council and SMEs Executive Agency).

Fuente: ``https://eismea.ec.europa.eu/funding-opportunities/calls-proposals_en``.

Medición en vivo (2026-11-18)
-----------------------------
* **Transporte**: HTML plano (16.151 bytes) servido por la plataforma ECL de la
  Comisión. La raíz ``https://eismea.ec.europa.eu`` **no** es el listado: redirige
  a ``/select-language?destination=/node/1`` (2.611 bytes, selector de idioma),
  así que el ``base_url`` de la fuente es la página de calls, no la home.
* **robots.txt**: ``200 text/plain`` (1.642 bytes), Drupal por defecto:
  ``User-agent: *`` con ``Disallow`` de ``/core/``, ``/profiles/``, ``/admin/``,
  ``/node/add/``, ``/comment/reply/``, ``/filter/tips`` y README/web.config.
  ``/funding-opportunities/calls-proposals_en`` está permitido.
* **Selectores medidos**: ``article`` = **5** nodos; 4 son tarjetas
  ``article.ecl-content-item`` con enlace de ficha y 1 es el bloque de filtros
  del listado (sin ``div.ecl-content-block__title a``) → **4 convocatorias**,
  **0 de navegación**. Listado sin paginación (el contador del propio sitio dice
  "Calls for proposals (4)").
* **Fechas**: cada tarjeta trae ``dl.ecl-description-list`` con
  ``Opening date`` (``<time datetime=…>``), ``Deadline model``
  (``Single-stage`` / ``Permanent``) y ``Deadline date``. **3 de 4** traen
  ``Deadline date`` (23 November 2026 / 10 December 2026 / 5 January 2027); la
  convocatoria permanente del EIC no publica cierre y sale con ``close_date=None``
  + marca ``close-date-unknown``.

Fechas autoritativas: sólo los términos ``Opening date`` y ``Deadline date``
producen fechas; se restauran **después** de ``thin_fill_candidates``, que si no
tomaría cualquier fecha del texto de la tarjeta.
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
    extract_open_date,
    fetch_httpx_text,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "eismea"
BASE_URL = "https://eismea.ec.europa.eu/funding-opportunities/calls-proposals_en"
ENTITY = "EISMEA — European Innovation Council and SMEs Executive Agency"
COUNTRY = "European Union"
REGION = "Europe"
ALLOWED_DOMAINS = ("eismea.ec.europa.eu",)
CATEGORIES = ["innovation", "convocatorias", "smes", "european-union"]

#: Tarjeta de convocatoria del listado (medido: 4 de 5 ``article``).
CARD_SELECTOR = "article.ecl-content-item"
#: Ficha de convocatoria.
DETAIL_PATH_RE = re.compile(r"^/funding-opportunities/calls-proposals/[a-z0-9_-]+_en/?$")
CLOSE_DATE_LABELS = ("Deadline date",)
OPEN_DATE_LABELS = ("Opening date",)

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown — la convocatoria declara modelo "
    "de plazo permanente o no publica 'Deadline date'; verificar en la ficha oficial]"
)

MAX_CANDIDATES = 40
REQUEST_TIMEOUT_SECONDS = 30


def is_detail_url(url: str) -> bool:
    """True cuando *url* es una ficha de convocatoria de EISMEA."""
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
    return urlparse(url).path.rstrip("/").rsplit("/", 1)[-1].removesuffix("_en")


def parse_deadline(text: str | None) -> datetime | None:
    if not text:
        return None
    return extract_close_date_from_labels(text, labels=CLOSE_DATE_LABELS)


def parse_opening(text: str | None) -> datetime | None:
    if not text:
        return None
    return extract_open_date(f"{OPEN_DATE_LABELS[0]} {clean_text(text)}")


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Marca explícita de cierre desconocido — nunca una fecha inventada."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"[:700]
    return candidate


def _definition_pairs(node) -> dict[str, str]:
    """Pares ``dt``/``dd`` de un ``ecl-description-list``, con la clave en minúsculas."""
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
class EismeaCallsConnector:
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
        """Parse sincrónico y testeable del listado (sin red)."""
        tree = HTMLParser(html or "")
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, tuple[datetime | None, datetime | None]] = {}
        seen: set[str] = set()
        for card in tree.css(CARD_SELECTOR):
            anchor = card.css_first(".ecl-content-block__title a[href]")
            if anchor is None:
                # Bloque de filtros/buscador del listado: no es convocatoria.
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

            pairs = _definition_pairs(card.css_first("dl.ecl-description-list"))
            close_date = parse_deadline(card.text())
            open_date = parse_opening(pairs.get("opening date"))
            authoritative[official_url] = (open_date, close_date)

            status_node = card.css_first(".ecl-label")
            status = clean_text(status_node.text()) if status_node is not None else ""
            model = pairs.get("deadline model", "")
            deadline_raw = pairs.get("deadline date", "")

            summary_bits = [bit for bit in (status, model, deadline_raw) if bit]
            candidate = OpportunityCandidate(
                title=title[:180],
                entity=ENTITY,
                country=COUNTRY,
                region=REGION,
                official_url=official_url,
                language="en",
                summary=" · ".join(summary_bits)[:700] or title,
                categories=list(CATEGORIES),
                topics=[SOURCE_KEY, *([model] if model else [])],
                raw_text=clean_text(card.text())[:2500] or title,
                confidence_score=0.85,
                open_date=open_date,
                close_date=close_date,
                application_url=official_url,
                external_id=slug_of(official_url),
            )
            candidates.append(candidate)
            if len(candidates) >= MAX_CANDIDATES:
                break

        filled = thin_fill_candidates(candidates)
        restored: list[OpportunityCandidate] = []
        for candidate in filled:
            # `thin_fill` tomaría cualquier fecha del texto de la tarjeta: sólo
            # los términos `Opening date` / `Deadline date` deciden las fechas.
            open_date, close_date = authoritative.get(candidate.official_url, (None, None))
            candidate.open_date = open_date
            candidate.close_date = close_date
            restored.append(candidate if close_date else mark_close_unknown(candidate))
        return restored

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        if not raw.content:
            return []
        return self.parse_html(raw.content, raw.url or self.base_url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not an EISMEA call page")
        return ValidationResult(ok=True)
