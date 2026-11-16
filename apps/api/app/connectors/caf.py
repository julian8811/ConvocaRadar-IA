"""CAF (Banco de Desarrollo de América Latina) convocatorias connector.

Fuente: ``https://www.caf.com/es/trabaja-con-nosotros/convocatorias/`` — listado
HTML paginado con tarjetas ``<article class="card">``. Cada tarjeta trae el
título en ``h3.card__title > a``, el enlace de detalle (relativo, con el slug
como último segmento), un país/área en ``p.p-overline`` (opcional), el estado
en ``p.card__capacitacion`` y el cierre en ``<strong>Cierre:</strong> <fecha>``
en español (``15 septiembre 2026``, ``21 de noviembre de 2026, 23:59 UTC-5``).

Reglas de parseo:
- Solo cuentan los enlaces que apuntan a una ficha del propio listado
  (``DETAIL_PATH_RE``): menú (empleo/licitaciones/inicio), paginación
  (``?page=N``) y pies de página quedan fuera por construcción, no por lista
  negra de textos.
- El cierre sale de ``extract_close_date`` sobre el texto de la tarjeta. Si la
  fecha es relativa (``hasta agotar cupos``), ambigua o no está publicada, el
  candidato se emite con ``close_date=None`` y marca explícita
  ``close-date-unknown``: nunca se inventa una fecha ni se declara "abierta".

Acceso: el sitio está detrás de Imperva/Incapsula; la petición HTTP simple
recibe un challenge JS (``_Incapsula_Resource``) en vez del listado. ``parse``
lo detecta y devuelve ``[]`` con log en lugar de candidatos basura. El fixture
versionado en ``tests/fixtures/caf_convocatorias_listing.html`` es el markup
real del listado (ver su cabecera).
"""

from __future__ import annotations

import re
from urllib.parse import urljoin, urlparse

import structlog
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import (
    BROWSER_UA,
    clean_text,
    extract_close_date,
    fetch_httpx_text,
    render_page_html,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "caf-convocatorias"
BASE_URL = "https://www.caf.com/es/trabaja-con-nosotros/convocatorias/"
ENTITY = "CAF - Banco de Desarrollo de América Latina"
COUNTRY = "América Latina"
ALLOWED_DOMAINS = ("caf.com", "www.caf.com")
CATEGORIES = ["convocatorias", "desarrollo", "turismo"]

# Ficha de convocatoria dentro del listado. Excluye el propio listado
# (``.../convocatorias/``), la paginación (``?page=N``, sin slug) y las
# secciones hermanas (``empleo``/``licitaciones``), que no comparten el path.
DETAIL_PATH_RE = re.compile(r"^/es/trabaja-con-nosotros/convocatorias/[^/?#]+/?$")

# Challenge Imperva/Incapsula servido en lugar del listado real. Marcadores
# estructurales del shell (el nombre del WAF puede aparecer en texto legitimo,
# p.ej. en una nota de procedencia del propio HTML, y no es un challenge).
CHALLENGE_MARKERS = ("_incapsula_resource", "incap_ses_", "request unsuccessful")

# Links del documento, para decidir si un HTML marcado por el WAF es el shell
# del challenge o el listado real con el script inyectado.
_HREF_RE = re.compile(r'href="([^"]+)"', re.IGNORECASE)

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown — verificar vigencia en la página oficial]"
)

MAX_CANDIDATES = 60

# Render-first (opt-in por conector, no cambia la conducta de los demás).
# El listado está detrás de Imperva/Incapsula: la respuesta plana es un shell
# JS de ~200 bytes que se recarga a sí mismo. Por eso se renderiza con Chromium
# que (a) ignora el error de certificado — www.caf.com no envía el intermedio y
# httpx/curl abortan con CERTIFICATE_VERIFY_FAILED — y (b) espera al DOM final
# con un predicado que rechaza el challenge. Si Playwright no está o falla, se
# vuelve al path httpx de siempre (que degrada a [] con el detector).
RENDER_WAIT_SELECTOR = "article.card a[href]"
RENDER_WAIT_SELECTOR_TIMEOUT_MS = 20000
RENDER_CHALLENGE_TIMEOUT_MS = 25000
RENDER_POST_WAIT_MS = 1000
RENDER_NAV_TIMEOUT_MS = 45000


def _has_detail_link(content: str) -> bool:
    """True when *content* carries at least one convocatoria detail link."""
    for href in _HREF_RE.findall(content or ""):
        if href.startswith("http"):
            path = urlparse(href).path
        else:
            path = href.split("?")[0].split("#")[0]
        if DETAIL_PATH_RE.match(path):
            return True
    return False


def is_challenge_page(content: str) -> bool:
    """True when *content* is the Incapsula/WAF challenge, not the listing.

    A WAF marker alone proves nothing: the Incapsula script is injected into
    *every* response, including the real listing (measured: the real 77-87 KB
    page contains ``_Incapsula_Resource``). The challenge shell is the response
    that carries the marker **and** no convocatoria detail link; that structural
    difference survives WAF script churn, which a marker list does not.
    """
    text = content or ""
    lowered = text.lower()
    if not any(marker in lowered for marker in CHALLENGE_MARKERS):
        return False
    return not _has_detail_link(text)


def is_detail_url(url: str) -> bool:
    """True when *url* is a CAF convocatoria detail page under /es/."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return bool(DETAIL_PATH_RE.match(parsed.path))


def canonical_url(url: str) -> str:
    """Drop query/fragment and normalise the trailing slash."""
    parsed = urlparse(url)
    path = parsed.path.rstrip("/") + "/"
    return f"{parsed.scheme}://{parsed.netloc}{path}"


def slug_of(url: str) -> str:
    path = urlparse(url).path.rstrip("/")
    return path.rsplit("/", 1)[-1]


def _card_node(anchor):
    """Ancestro ``article`` de la tarjeta (la fecha vive en un ``p`` hermano)."""
    node = anchor
    for _ in range(4):
        node = node.parent
        if node is None:
            return None
        if (getattr(node, "tag", "") or "").lower() == "article":
            return node
    return None


def _node_text(node) -> str:
    return clean_text(node.text()) if node is not None else ""


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Marca explícita de cierre desconocido (sin fecha no hay apertura)."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    if "desconocido" not in (candidate.summary or "").lower():
        candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


@register(SOURCE_KEY)
class CafConvocatoriasConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        rendered = await self._fetch_rendered()
        if rendered is not None:
            return rendered
        # Fallback: sin navegador (CI) o render fallido → path HTTP clásico.
        # Sin TLS válido httpx levanta; con challenge devuelve el shell y
        # ``parse`` lo detecta y devuelve [] (nunca candidatos basura).
        final_url, content, content_type = await fetch_httpx_text(
            self.base_url,
            fallback_content_type="text/html",
            timeout_seconds=30,
            retries=1,
        )
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=content,
            content_type=content_type,
        )

    async def _fetch_rendered(self) -> RawSourceResult | None:
        """Render-first path. ``None`` means "no browser": use the httpx path."""
        try:
            final_url, content, content_type = await render_page_html(
                self.base_url,
                wait_until="domcontentloaded",
                timeout_ms=RENDER_NAV_TIMEOUT_MS,
                wait_selector=RENDER_WAIT_SELECTOR,
                wait_selector_timeout_ms=RENDER_WAIT_SELECTOR_TIMEOUT_MS,
                post_wait_ms=RENDER_POST_WAIT_MS,
                user_agent=BROWSER_UA,
                ignore_https_errors=True,
                content_ready=lambda html: not is_challenge_page(html),
                content_ready_timeout_ms=RENDER_CHALLENGE_TIMEOUT_MS,
            )
        except Exception as exc:
            logger.warning(
                "caf_convocatorias_render_unavailable", url=self.base_url, error=str(exc)
            )
            return None
        if not content:
            return None
        if is_challenge_page(content):
            logger.warning("caf_convocatorias_render_still_challenge", url=final_url)
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=content,
            content_type=content_type,
        )

    def parse_html(self, html: str, page_url: str) -> list[OpportunityCandidate]:
        """Parse sincrónico y testeable del listado (sin red)."""
        if is_challenge_page(html):
            logger.warning("caf_convocatorias_challenge_page", url=page_url)
            return []
        tree = HTMLParser(html)
        candidates: list[OpportunityCandidate] = []
        seen: set[str] = set()
        for anchor in tree.css("a[href]"):
            href = (anchor.attributes.get("href") or "").strip()
            if not href or href.startswith(("#", "mailto:", "javascript:")):
                continue
            link = urljoin(page_url, href)
            if not is_detail_url(link):
                continue
            title = clean_text(anchor.text())
            # La primera <a> de cada tarjeta envuelve la imagen y no lleva texto:
            # solo el ancla del h3.card__title aporta título.
            if len(title) < 8:
                continue
            official_url = canonical_url(link)
            if official_url in seen:
                continue
            seen.add(official_url)
            card = _card_node(anchor)
            text = _node_text(card) or title
            close_date = extract_close_date(text)
            country_node = card.css_first("p.p-overline") if card is not None else None
            state_node = card.css_first("p.card__capacitacion") if card is not None else None
            country = _node_text(country_node)
            state = _node_text(state_node)
            summary_parts = [part for part in (state, text) if part]
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=ENTITY,
                    country=country or COUNTRY,
                    official_url=official_url,
                    summary=" — ".join(summary_parts)[:700] or title,
                    categories=list(CATEGORIES),
                    topics=[SOURCE_KEY],
                    raw_text=text[:2500] or title,
                    confidence_score=0.7,
                    close_date=close_date,
                    external_id=slug_of(official_url),
                )
            )
            if len(candidates) >= MAX_CANDIDATES:
                break
        filled = thin_fill_candidates(candidates)
        return [mark_close_unknown(cand) if cand.close_date is None else cand for cand in filled]

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_html(raw.content, raw.url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not a CAF convocatoria detail page")
        return ValidationResult(ok=True)
