"""GrantConnect (Australia) grant opportunity connector.

Fuente: ``https://www.grants.gov.au/Go/List`` — listado de oportunidades
vigentes servido **por el servidor** (ASP.NET MVC): no hace falta navegador.
Medido en vivo 2026-11-17: 138.031 bytes, 15 tarjetas ``article[role=article]``
por página, paginación por ``?page=N`` (121 registros, 9 páginas) y orden por
defecto *Close Date & Time ascending*, que es justo el orden útil para un
radar. Una página extra (``MAX_PAGES = 2``) cubre las 30 fechas más próximas
sin disparar el presupuesto de dominio.

Estructura de cada tarjeta (verificada, no por texto libre)::

    <article role="article">
      <p class="font20" role="heading" aria-level="2">Título</p>
      <div class="list-desc"><span>GO ID:</span><div class="list-desc-inner">
        <a href="/Go/Show?GoUuid=…">GO8650</a></div></div>
      <div class="list-desc"><span>Close Date & Time:</span>
        <div class="list-desc-inner">18-Nov-2026 2:00 pm (ACT Local Time)</div></div>
      <div class="list-desc"><span>Agency:</span>…</div>
      <div class="list-desc"><span>Primary Category:</span>…</div>
      <div class="list-desc"><span>Description:</span>…</div>

Cierre: ``18-Nov-2026 2:00 pm (ACT Local Time)`` — el helper compartido no
reconoce el mes abreviado con guiones, así que se cae a ``parse_date_text``
(que sí, y ya aplica la ventana de años). ``Ongoing`` u otra cadena sin fecha
→ ``close_date=None`` + marca ``close-date-unknown``: nunca se inventa.

Acceso y política: ``robots.txt`` es legible (200 text/plain, 152 bytes) y sólo
prohíbe ``/Search/*``, ``/Reports/*`` y ``/admin*``. Ni ``/Go/List`` ni
``/Go/Show`` quedan cubiertos, así que el rastreo del listado y de las fichas
está permitido. No hay login ni API: HTTP plano alcanza, CI no depende de
Chromium.

Anti-bot: el detector es estructural (marcador de WAF **y** cero enlaces de
detalle), nunca por marcador solo — lección de L4/CAF.
"""

from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import parse_qs, urljoin, urlparse

import structlog
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import (
    clean_text,
    extract_close_date,
    fetch_httpx_text,
    parse_date_text,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "grantconnect-au"
BASE_URL = "https://www.grants.gov.au/"
LIST_URL = "https://www.grants.gov.au/Go/List"
ENTITY = "Australian Government — GrantConnect"
COUNTRY = "Australia"
ALLOWED_DOMAINS = ("grants.gov.au", "www.grants.gov.au")
CATEGORIES = ["grants", "government", "australia"]

# Una página = 15 tarjetas (medido). Dos páginas por corrida es el presupuesto
# de este conector: las 30 fechas más próximas del orden por defecto.
PAGE_SIZE = 15
MAX_PAGES = 2
MAX_CANDIDATES = PAGE_SIZE * MAX_PAGES

# Ficha: /Go/Show?GoUuid=<uuid>. El listado (/Go/List) y los demás listados
# (/gd/list, /ga/list, /fo/list) viven en otros paths.
DETAIL_PATH = "/go/show"
DETAIL_ID_PARAM = "gouuid"

# Marcadores de challenge/WAF (Cloudflare, Imperva/Incapsula, DataDome).
CHALLENGE_MARKERS = (
    "just a moment",
    "attention required",
    "cf-browser-verification",
    "challenge-platform",
    "_incapsula_resource",
    "incap_ses_",
    "captcha-delivery",
    "request unsuccessful",
)

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown — verificar vigencia en la página oficial]"
)

# Etiquetas de los pares ``<span>Label:</span><div class="list-desc-inner">``.
_FIELD_LABELS = {
    "go id": "reference",
    "close date & time": "close",
    "close date and time": "close",
    "agency": "agency",
    "primary category": "category",
    "description": "description",
}


def _is_allowed_host(url: str) -> bool:
    return (urlparse(url).hostname or "").lower() in ALLOWED_DOMAINS


def _query_param(url: str, name: str) -> str:
    """First value of *name* in the query string, case-insensitive on the key.

    El sitio sirve ``?GoUuid=`` (camelCase) y ``parse_qs`` conserva el caso:
    comparar contra ``"gouuid"`` a secas deja pasar la ficha como no-ficha.
    """
    params = {key.lower(): values for key, values in parse_qs(urlparse(url).query).items()}
    values = params.get(name.lower()) or []
    return (values[0] if values else "").strip()


def is_detail_url(url: str) -> bool:
    """True when *url* is a GrantConnect ficha (``/Go/Show?GoUuid=…``)."""
    parsed = urlparse(url)
    if not _is_allowed_host(url):
        return False
    if parsed.path.rstrip("/").lower() != DETAIL_PATH:
        return False
    return bool(_query_param(url, DETAIL_ID_PARAM))


def has_detail_link(content: str) -> bool:
    """True when *content* carries at least one ficha link.

    Parsed with the real HTML parser instead of a quote-sensitive regex: the
    listing serves ``href="/Go/Show?GoUuid=…"``, and a regex missed the
    single-quoted variant on other sites (UNGM lesson).
    """
    for anchor in HTMLParser(content or "").css("a[href]"):
        href = (anchor.attributes.get("href") or "").strip()
        if not href or href.startswith(("#", "mailto:", "javascript:")):
            continue
        if is_detail_url(urljoin(BASE_URL, href)):
            return True
    return False


def is_challenge_page(content: str) -> bool:
    """True when *content* is an anti-bot shell, not the opportunity listing.

    Structural on purpose: a WAF marker alone proves nothing (the script is
    injected into good pages too — measured on CAF, L4). The challenge is the
    response that carries the marker **and** no ficha link.
    """
    text = content or ""
    lowered = text.lower()
    if not any(marker in lowered for marker in CHALLENGE_MARKERS):
        return False
    return not has_detail_link(text)


def close_date_from(text: str | None) -> datetime | None:
    """Close date of a ``Close Date & Time`` cell (or None, never invented)."""
    value = clean_text(text)
    if not value:
        return None
    return extract_close_date(value) or parse_date_text(value)


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Marca explícita de cierre desconocido (sin fecha no hay apertura)."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    if "desconocido" not in (candidate.summary or "").lower():
        candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


def _node_text(node) -> str:
    return clean_text(node.text()) if node is not None else ""


def card_fields(article) -> dict[str, str]:
    """Map the ``list-desc`` label/value pairs of one card to stable keys."""
    fields: dict[str, str] = {}
    for block in article.css("div.list-desc"):
        label = _node_text(block.css_first("span")).rstrip(":").strip().lower()
        key = _FIELD_LABELS.get(label)
        if not key or key in fields:
            continue
        fields[key] = _node_text(block.css_first("div.list-desc-inner"))
    return fields


def _detail_anchor(article):
    for anchor in article.css("a[href]"):
        href = (anchor.attributes.get("href") or "").strip()
        if not href:
            continue
        link = urljoin(BASE_URL, href)
        if is_detail_url(link):
            return anchor, link
    return None, None


def _slug(url: str) -> str:
    uuid = _query_param(url, DETAIL_ID_PARAM)
    return uuid or urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]


def list_page_url(page: int) -> str:
    """URL of one listing page (page 1 is the bare list URL, as the site does)."""
    return LIST_URL if page <= 1 else f"{LIST_URL}?page={page}"


def count_cards(content: str) -> int:
    """Number of cards in a listing fragment (0 for a challenge/empty page)."""
    if not (content or "").strip():
        return 0
    return len(HTMLParser(content).css('article[role="article"]'))


@register(SOURCE_KEY)
class GrantConnectAuConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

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
                logger.warning("grantconnect_fetch_failed", page=page, error=str(exc))
                break
            if is_challenge_page(content):
                logger.warning("grantconnect_challenge_page", page=page)
                break
            cards = count_cards(content)
            if cards == 0:
                logger.warning("grantconnect_empty_page", page=page)
                break
            pages.append(content)
            if cards < PAGE_SIZE:
                break
        content = "\n".join(pages)
        if not content:
            logger.warning("grantconnect_no_pages", url=self.base_url)
        return RawSourceResult(
            source_key=self.source_key,
            url=self.base_url,
            content=content,
            content_type="text/html",
            metadata={"pages": len(pages), "list_url": LIST_URL},
        )

    def parse_html(self, html: str, page_url: str) -> list[OpportunityCandidate]:
        """Parse sincrónico y testeable del listado (sin red)."""
        if is_challenge_page(html):
            logger.warning("grantconnect_challenge_in_parse", url=page_url)
            return []
        tree = HTMLParser(html or "")
        candidates: list[OpportunityCandidate] = []
        seen: set[str] = set()
        for article in tree.css('article[role="article"]'):
            anchor, official_url = _detail_anchor(article)
            if official_url is None or official_url in seen:
                continue
            fields = card_fields(article)
            title = _node_text(article.css_first("p.font20")).strip()
            if len(title) < 5 and anchor is not None:
                # El atributo title trae "Full Details for <título>".
                title = clean_text((anchor.attributes.get("title") or "")).removeprefix(
                    "Full Details for "
                )
            if len(title) < 5:
                continue
            seen.add(official_url)
            reference = fields.get("reference", "")
            agency = fields.get("agency") or ENTITY
            category = fields.get("category", "")
            description = fields.get("description", "")
            close_date = close_date_from(fields.get("close"))
            summary_parts = [part for part in (category, agency, description) if part]
            categories = [*CATEGORIES] + ([category] if category else [])
            topics = [SOURCE_KEY] + ([reference] if reference else [])
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=agency,
                    country=COUNTRY,
                    official_url=official_url,
                    language="en",
                    summary=" — ".join(summary_parts)[:700] or title,
                    categories=categories,
                    topics=topics,
                    raw_text=" — ".join(
                        part for part in (title, reference, agency, category, description) if part
                    )[:2500],
                    confidence_score=0.8,
                    close_date=close_date,
                    external_id=reference or _slug(official_url),
                )
            )
            if len(candidates) >= MAX_CANDIDATES:
                break
        if not candidates:
            logger.warning("grantconnect_no_candidates", url=page_url)
        filled = thin_fill_candidates(candidates)
        return [mark_close_unknown(cand) if cand.close_date is None else cand for cand in filled]

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_html(raw.content, raw.url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not a GrantConnect ficha (/Go/Show)")
        return ValidationResult(ok=True)
