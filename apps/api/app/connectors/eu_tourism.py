"""EU tourism funding (DG MOVE) connector.

Fuente del documento: ``https://transport.ec.europa.eu/tourism/eu-funding-and-businesses_en``
— landing Drupal que **no** publica convocatorias (verificado en vivo el
2026-11-17: 92 KB, sólo prosa y enlaces a subpáginas y a otros portales). Los
datos viven en la subsección que la propia landing enlaza como "guide on EU
funding for tourism":

``https://transport.ec.europa.eu/tourism/eu-funding-and-businesses/guide-eu-funding-tourism_en``

Por eso el ``base_url`` de catálogo es la URL del documento (identidad de
fuente, S1) y la petición va a la guía, que es donde están las llamadas con
fecha. Se documenta aquí y en la entrada de ``seed.py``.

Descubrimiento de transporte: la sección es Drupal servido en HTML.
``/rss.xml`` responde ``404`` y la guía es una página de contenido (no una
vista con feed), así que no hay RSS ni JSON que preferir: HTML plano, sin
navegador.

Estructura verificada (por marcado, no por texto suelto)
--------------------------------------------------------
La guía agrupa las convocatorias en un acordeón
(``details.ecl-accordion__item`` → ``.ecl-accordion__content``) con secciones
``h3`` y listas ``ul[type=disc]``. Cada oportunidad es un ``<li>`` con al menos
un ``<a>`` y, en el mismo texto, o bien una fecha de cierre publicada
(``Deadline <strong>5 November 2026</strong> (17:00)``, ``deadline for receipt
of tenders <strong>18 November 2026</strong>``, ``planned closing 4 May and 30
September 2027``) o bien una marca de convocatoria abierta sin fecha
("continually open", "continuously open").

Reglas de parseo:
- Sólo cuentan los ``<li>`` con enlace **y** con fecha reconocida o marca de
  convocatoria abierta. El relleno de la guía (Erasmus+, Pact for Skills,
  "EU funding for beginners", TAIEX…) queda fuera por no cumplir ninguna de las
  dos condiciones, no por lista negra de textos.
- ``official_url`` es el enlace del item, absolutizado (normalmente la ficha del
  topic/tender en el portal Funding & Tenders).
- ``close_date`` sale de ``extract_close_date`` y ``open_date`` de
  ``extract_open_date`` sobre el texto del item; una convocatoria de dos stages
  ("4 May and 30 September 2027") se queda con el cierre más tardío.
- Item abierto sin fecha publicada → ``close_date=None`` y marca explícita
  ``close-date-unknown``: nunca una fecha inventada.

Política: ``robots.txt`` legible (``200 text/plain``, Drupal por defecto) y no
prohíbe ``/tourism/`` (sólo ``/admin/``, ``/search/``, ``/user/…`` etc.). Una
sola petición por corrida.

Anti-bot: sin marcador de WAF en la guía (medido). Si apareciera, aplica la regla
estructural de ``caf.py`` (marcador **y** cero enlaces de detalle).
"""

from __future__ import annotations

import re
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

SOURCE_KEY = "eu-tourism-funding"
# Identidad de catálogo: la URL exacta que reporta el documento.
BASE_URL = "https://transport.ec.europa.eu/tourism/eu-funding-and-businesses_en"
# Sección que sí publica las convocatorias (enlazada desde la landing).
GUIDE_URL = (
    "https://transport.ec.europa.eu/tourism/eu-funding-and-businesses/guide-eu-funding-tourism_en"
)
SOURCE_HOST = "transport.ec.europa.eu"
ALLOWED_DOMAINS = ("transport.ec.europa.eu",)
ENTITY = "European Commission — DG MOVE (tourism)"
COUNTRY = "European Union"
REGION = "Europe"
CATEGORIES = ["convocatorias", "turismo", "european-union"]

# Convocatorias sin fecha publicada, reconocidas por su propio texto. "rolling
# basis" queda fuera a propósito: la guía lo usa para asistencia técnica
# (TAIEX), que no es una convocatoria con plazo.
OPEN_ENDED_MARKERS = ("continually open", "continuously open")

# Corte del título: el texto del item sigue con la letra pequeña del deadline.
TITLE_TAIL_RE = re.compile(
    r"\s*(?:[;,]?\s*)(?:deadline|planned opening|planned closing|applications?\s+"
    r"(?:continually|continuously)|requests?\s+(?:are\s+)?reviewed)\b",
    re.IGNORECASE,
)
# Identificador de la convocatoria dentro del texto (topic HORIZON o referencia
# de tender del portal). Si no aparece, se usa la última pieza de la URL.
IDENTIFIER_RE = re.compile(r"\b(HORIZON-[A-Z0-9][A-Z0-9-]+|[A-Z][A-Z0-9]{1,9}/\d{4}/[A-Z0-9-]+)")

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown — convocatoria abierta sin fecha publicada]"
)

MAX_CANDIDATES = 40
REQUEST_TIMEOUT_SECONDS = 30


def is_challenge_marker(text: str) -> bool:
    """True when the response carries a WAF challenge marker.

    Kept for symmetry with ``caf.py``: a marker alone never discards a page —
    the caller only rejects when there is also no candidate, i.e. the structural
    rule (marker **and** zero detail links).
    """
    lowered = (text or "").lower()
    return any(
        marker in lowered
        for marker in (
            "just a moment",
            "attention required",
            "human verification",
            "request unsuccessful",
        )
    )


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit "unknown close date" mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    if "desconocido" not in (candidate.summary or "").lower():
        candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


def is_open_ended(text: str) -> bool:
    lowered = (text or "").lower()
    return any(marker in lowered for marker in OPEN_ENDED_MARKERS)


def title_from_item_text(text: str) -> str:
    """Cut the item text before the deadline wording and tidy the tail."""
    match = TITLE_TAIL_RE.search(text or "")
    title = (text[: match.start()] if match else (text or "")).strip()
    title = title.strip(" ;,:—–-")
    return clean_text(title)


def identifier_of(text: str, url: str) -> str:
    match = IDENTIFIER_RE.search(text or "")
    if match:
        return match.group(1).rstrip("/")
    path = urlparse(url).path.rstrip("/")
    return path.rsplit("/", 1)[-1] or url


@register(SOURCE_KEY)
class EuTourismFundingConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        final_url, content, content_type = await fetch_httpx_text(
            GUIDE_URL,
            fallback_content_type="text/html",
            timeout_seconds=REQUEST_TIMEOUT_SECONDS,
            retries=1,
        )
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=content,
            content_type=content_type,
            metadata={"catalog_base_url": self.base_url},
        )

    def parse_html(self, html: str, page_url: str) -> list[OpportunityCandidate]:
        """Sync, testable parse of the guide (no network)."""
        tree = HTMLParser(html or "")
        root = tree.css_first("main") or tree.css_first("body") or tree
        candidates: list[OpportunityCandidate] = []
        seen: set[str] = set()
        for item in root.css("li"):
            anchor = item.css_first("a[href]")
            if anchor is None:
                continue
            href = (anchor.attributes.get("href") or "").strip()
            if not href or href.startswith(("#", "mailto:", "javascript:")):
                continue
            url = urljoin(page_url, href)
            if not url.startswith(("http://", "https://")):
                continue
            text = clean_text(item.text())
            if len(text) < 12:
                continue
            close_date = extract_close_date(text)
            open_ended = is_open_ended(text)
            if close_date is None and not open_ended:
                # Relleno sin fecha ni marca de convocatoria abierta: ruido.
                continue
            if url in seen:
                continue
            seen.add(url)

            title = title_from_item_text(text) or clean_text(anchor.text()) or text[:180]
            if len(title) < 8:
                title = clean_text(anchor.text()) or text[:180]
            open_date = extract_open_date(text)

            summary_bits = [bit for bit in (text,) if bit]
            candidate = OpportunityCandidate(
                title=title[:180],
                entity=ENTITY,
                country=COUNTRY,
                region=REGION,
                official_url=url,
                summary=" · ".join(summary_bits)[:700] or title,
                categories=list(CATEGORIES),
                topics=[SOURCE_KEY],
                raw_text=text[:2500],
                confidence_score=0.7,
                open_date=open_date,
                close_date=close_date,
                application_url=url,
                external_id=identifier_of(text, url),
            )
            candidates.append(candidate)
            if len(candidates) >= MAX_CANDIDATES:
                break

        if not candidates and is_challenge_marker(html or ""):
            # Estructural: marcador de WAF **y** cero candidatos.
            logger.warning("eu_tourism_funding_challenge_page", url=page_url)

        filled = thin_fill_candidates(candidates)
        return [mark_close_unknown(cand) if cand.close_date is None else cand for cand in filled]

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_html(raw.content, raw.url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not candidate.official_url.startswith(("https://", "http://")):
            return ValidationResult(ok=False, reason="URL is not absolute")
        return ValidationResult(ok=True)
