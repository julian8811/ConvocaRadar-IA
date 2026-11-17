"""GrantBite (agregador mundial de financiación) connector.

Fuente: ``https://www.grantbite.com/en/coverage`` es una página de marketing
(427 KB, 49 enlaces, 0 convocatorias). El listado real vive en ``/en/funding``,
un Next.js que **sí** hace SSR del contenido: ``GET /en/funding`` responde
``200 text/html`` 253.560 bytes en 0,7 s con ``Results 3970`` y 5 tarjetas
``data-test="funding-card"``; ``?page=2`` y ``?page=3`` devuelven 5 tarjetas
distintas desde el servidor. Contrato verificado en vivo (2026-11-17).

Estructura de cada tarjeta (medida, no por texto libre):

    <div ... data-test="funding-card" data-permalink="<slug>">
      <span data-test="funding-availability-badge" data-availability="open|unknown">
      <h2>Título</h2>
      <span class="... capitalize">grant</span>          (tipo: grant/loan)
      <div data-testid="wrapper">descripción …</div>
      <p><span>Region:</span>European Union</p>
      <p><span>Funding Provider:</span>European Commission</p>
      <p><span>Beneficiaries:</span>…</p>
      <p><span>Maximum Amount:</span>800,000 €</p>
      <p><span>Deadline:</span>December 31, 2027</p>
      <a href="/en/funding/<slug>">Show Details</a>

Cierre: el par ``Deadline`` de la tarjeta, pasado por el helper compartido. Las
tarjetas con ``data-availability="unknown"`` **no** publican fecha →
``close_date=None`` + marca ``close-date-unknown``: nunca se inventa.

Anti-bot (L9) — **éste es el motivo del ``enabled: False``**. La ruta no sirve al
cliente del proyecto: medido el mismo minuto del 2026-11-17, ``curl`` con UA de
Chrome recibe ``200`` con el listado completo (253.896 bytes), mientras
``httpx`` —el cliente que usa este repo vía ``fetch_httpx_text``— recibe
``403`` de Cloudflare (5.662 bytes, ``server: cloudflare``, título
"Attention Required! | Cloudflare", 0 tarjetas), con UA de Chrome, con juego
completo de cabeceras de navegador y sin UA. El discriminador es la huella
TLS/HTTP del cliente, no la URL ni la política del sitio. Un navegador real
tampoco pasa: Chromium headless y headful bajo Xvfb detrás de mitmproxy dan
``403`` "Attention Required!" en ``/en/funding``. O sea: hoy no hay transporte
que traiga el listado; el conector queda escrito, con el parse verificado
contra la captura real, para el día que Cloudflare deje pasar al cliente (otra
red, otro egress o un cambio del sitio).

Mientras eso no ocurra, ``fetch()`` degrada a 0 candidatos y registra el 403:
nunca basura, nunca una corrida que rompa.

Política: ``robots.txt`` (200 text/plain, 2.042 bytes) es legible y permisivo
para el listado: ``Disallow`` sólo de ``/private``, ``/home/``, ``/admin/``,
``/api/`` y ``/funding?q=`` (buscador). ``/en/funding`` y ``/en/funding?page=N``
no están cubiertos, y el fichero declara explícitamente que los bots de
búsqueda/asistentes son bienvenidos. El sitio **no publica** página de términos
(``/en/terms`` → 404): la política verificable por máquina es ``robots.txt``,
más una petición diaria de 6 páginas. Lo que **no** se toca es ``/api/``.
"""

from __future__ import annotations

from urllib.parse import urljoin, urlparse

import structlog
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import (
    clean_text,
    extract_close_date,
    fetch_httpx_text,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "grantbite"
BASE_URL = "https://www.grantbite.com/en/funding"
ENTITY = "GrantBite"
COUNTRY = "International"
ALLOWED_DOMAINS = ("grantbite.com", "www.grantbite.com")
CATEGORIES = ["grants", "funding", "international"]

# 5 tarjetas por página medida; 6 páginas = 30 convocatorias con ~6 peticiones
# (≈4 s medidos), muy por debajo del presupuesto por fuente (L6). El catálogo
# declara 3.970 resultados: la corrida guarda la primera página del orden del
# sitio y no intenta barrerlo entero.
PAGE_SIZE = 5
MAX_PAGES = 6
MAX_CANDIDATES = PAGE_SIZE * MAX_PAGES

DETAIL_PATH_PREFIX = "/en/funding/"
LIST_PATH = "/en/funding"

CHALLENGE_MARKERS = (
    "just a moment",
    "attention failed",
    "attention required",
    "cf-browser-verification",
    "challenge-platform",
    "_incapsula_resource",
    "incap_ses_",
    "captcha-delivery",
    "request unsuccessful",
)

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = "(close date unknown — verify on the funder's page)"

# Pares ``<p><span>Label:</span>Value</p>`` de la tarjeta.
_FIELD_LABELS = {
    "region": "region",
    "funding provider": "provider",
    "beneficiaries": "beneficiaries",
    "maximum amount": "amount",
    "managed by": "managed_by",
    "deadline": "deadline",
    "sectors": "sectors",
}


def list_page_url(page: int) -> str:
    """URL of one listing page (page 1 is the bare list URL, as the site does)."""
    return BASE_URL if page <= 1 else f"{BASE_URL}?page={page}"


def detail_url(permalink: str) -> str:
    """Absolute detail URL for a card's ``data-permalink`` slug."""
    slug = clean_text(permalink).strip("/")
    return urljoin(f"{BASE_URL}/", slug)


def is_detail_url(url: str) -> bool:
    """True when *url* is a GrantBite ficha (``/en/funding/<slug>``)."""
    parsed = urlparse(url or "")
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    path = parsed.path.rstrip("/")
    return path.startswith(DETAIL_PATH_PREFIX) and len(path) > len(DETAIL_PATH_PREFIX)


def count_cards(content: str) -> int:
    """Number of funding cards in a listing fragment (0 for a challenge page)."""
    if not (content or "").strip():
        return 0
    return len(HTMLParser(content).css('[data-test="funding-card"]'))


def is_challenge_page(content: str) -> bool:
    """True when *content* is an anti-bot shell, not the opportunity listing.

    Structural on purpose: a WAF marker alone proves nothing (the script is
    injected into good pages too — measured on CAF, L4). The challenge is the
    response that carries the marker **and** no funding card.
    """
    text = content or ""
    lowered = text.lower()
    if not any(marker in lowered for marker in CHALLENGE_MARKERS):
        return False
    return count_cards(text) == 0


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Marca explícita de cierre desconocido (sin fecha no hay apertura)."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    if "close date unknown" not in (candidate.summary or "").lower():
        candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}".strip()
    return candidate


def card_fields(card) -> dict[str, str]:
    """Map the ``<p><span>Label:</span>Value</p>`` pairs of one card."""
    fields: dict[str, str] = {}
    for paragraph in card.css("p"):
        label_node = paragraph.css_first("span")
        if label_node is None:
            continue
        label = clean_text(label_node.text()).rstrip(":").strip().lower()
        key = _FIELD_LABELS.get(label)
        if not key or key in fields:
            continue
        value = clean_text(paragraph.text())
        # ``paragraph.text()`` incluye la etiqueta: se recorta su prefijo.
        if value.lower().startswith(label):
            value = value[len(label) :].lstrip(": ").strip()
        if value:
            fields[key] = value
    return fields


def card_type(card) -> str:
    """Funding type badge of the card (``grant``, ``loan``, …) or ``""``."""
    node = card.css_first("span.capitalize")
    return clean_text(node.text()) if node is not None else ""


def card_description(card) -> str:
    node = card.css_first('[data-testid="wrapper"]')
    return clean_text(node.text()) if node is not None else ""


def parse_card(card) -> OpportunityCandidate | None:
    """Candidate for one ``data-test="funding-card"`` node, or ``None``."""
    title_node = card.css_first("h2")
    title = clean_text(title_node.text()) if title_node is not None else ""
    permalink = clean_text(card.attributes.get("data-permalink"))
    if not title or not permalink:
        return None
    url = detail_url(permalink)
    if not is_detail_url(url):
        return None

    fields = card_fields(card)
    kind = card_type(card)
    region = fields.get("region", "")
    summary_parts = [
        part
        for part in (kind, region, fields.get("provider", ""), fields.get("sectors", ""))
        if part
    ]
    categories = list(CATEGORIES) + ([kind] if kind else [])
    candidate = OpportunityCandidate(
        title=title[:200],
        entity=fields.get("provider") or fields.get("managed_by") or ENTITY,
        country=region or COUNTRY,
        official_url=url,
        language="en",
        summary=" — ".join(summary_parts)[:700] or title,
        categories=categories,
        topics=[SOURCE_KEY],
        eligible_applicants=([fields["beneficiaries"]] if fields.get("beneficiaries") else []),
        raw_text=" — ".join(
            part
            for part in (
                title,
                card_description(card),
                *[f"{label}: {value}" for label, value in fields.items()],
            )
            if part
        )[:2500],
        confidence_score=0.75,
        close_date=extract_close_date(fields.get("deadline", "")),
        funding_amount_raw=fields.get("amount"),
        external_id=permalink,
        region=region or None,
    )
    if candidate.close_date is None:
        candidate = mark_close_unknown(candidate)
    return candidate


@register(SOURCE_KEY)
class GrantbiteConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL
    LIST_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        pages: list[str] = []
        for page in range(1, MAX_PAGES + 1):
            try:
                _, content, _ = await fetch_httpx_text(
                    list_page_url(page),
                    fallback_content_type="text/html",
                    timeout_seconds=30,
                    retries=1,
                    playwright_fallback=False,
                )
            except Exception as exc:  # red caída: se conserva lo ya obtenido
                logger.warning("grantbite_fetch_failed", page=page, error=str(exc))
                break
            if is_challenge_page(content):
                logger.warning("grantbite_challenge_page", page=page)
                break
            cards = count_cards(content)
            if cards == 0:
                logger.warning("grantbite_empty_page", page=page)
                break
            pages.append(content)
            if cards < PAGE_SIZE:
                break
        content = "\n".join(pages)
        if not content:
            logger.warning("grantbite_no_pages", url=self.base_url)
        return RawSourceResult(
            source_key=self.source_key,
            url=self.base_url,
            content=content,
            content_type="text/html",
            metadata={"pages": len(pages), "list_url": BASE_URL},
        )

    def parse_html(self, html: str, page_url: str) -> list[OpportunityCandidate]:
        """Parse sincrónico y testeable del listado (sin red)."""
        if is_challenge_page(html):
            logger.warning("grantbite_challenge_in_parse", url=page_url)
            return []
        tree = HTMLParser(html or "")
        candidates: list[OpportunityCandidate] = []
        seen: set[str] = set()
        for card in tree.css('[data-test="funding-card"]'):
            candidate = parse_card(card)
            if candidate is None or candidate.official_url in seen:
                continue
            seen.add(candidate.official_url)
            candidates.append(candidate)
            if len(candidates) >= MAX_CANDIDATES:
                break
        if not candidates:
            logger.warning("grantbite_no_candidates", url=page_url)
        return thin_fill_candidates(candidates)

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_html(raw.content, raw.url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(
                ok=False, reason="URL is not a GrantBite ficha (/en/funding/<slug>)"
            )
        return ValidationResult(ok=True)
