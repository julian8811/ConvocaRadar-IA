"""Wazoku / InnoCentive open challenges connector — render-first (sin HTML servido).

El documento apunta a ``https://www.wazoku.com/innocentive/``. Medido en vivo
(2026-11-17) ese path es **una página de marketing de WordPress**: 211 KB de
tema, sin un solo enlace a un reto. Los retos viven en el listado hermano que
la propia página enlaza, ``https://www.innocentive.com/challenges/`` (misma
empresa, host distinto):

- ``www.wazoku.com`` y ``www.innocentive.com`` **cortan la conexión** a clientes
  HTTP con la huella de curl: código ``000`` (``SSL_ERROR_SYSCALL`` después del
  handshake TLS), también con ``--http1.1`` y TLS 1.2 forzado, y ``robots.txt``
  incluido. No es un WAF con página de bloqueo: no hay respuesta.
- ``httpx`` **sí** pasa (medido 2026-11-17 en el fetch real del conector:
  98.771 bytes con 16 tarjetas), así que el conector pide por httpx primero y
  sólo escala a navegador si esa página no trae tarjetas.
- Chromium real (headless y headful, por mitmproxy) también recibe ``200`` y
  renderiza el listado: 136.999 bytes, 15 tarjetas y paginación a
  ``/challenges/page/2/``. Ese es el camino de escalada.
- Paginación: pedir ``/challenges/page/2/`` por HTTP devuelve **la misma
  página 1** (mismo contenido), así que el conector corta cuando una página
  repite el contenido de la anterior en vez de duplicar candidatos.

Estructura de tarjeta (medida):

    <div class="flex overflow-hidden flex-col bg-white rounded-lg border shadow-lg">
      <a href="https://www.innocentive.com/challenges/<slug>/">…</a>
      <p class="text-lg font-semibold leading-snug text-gray-900 line-clamp-3">
        On-Demand Manufacturing of Spare Parts for Equipment Maintenance</p>
      <p>Closing date: <span class="font-bold">7th Dec 2026</span></p>
      <p>Award: <span …>$20,000</span></p>

Cierre: el sitio publica el ordinal británico (``7th Dec 2026``). El helper
compartido no come el sufijo ordinal, así que se normaliza antes de llamarlo
(``7th Dec 2026`` → ``7 Dec 2026``) y se pasa por ``parse_date_text``; si la
tarjeta no trae cierre, el candidato queda con ``close_date=None`` + marca
``close-date-unknown``: nunca se inventa.

Política: ``robots.txt`` de ``www.innocentive.com`` (177 bytes, leído con
navegador porque a curl le cortan la conexión) dice ``User-agent: * / Disallow:``
— nada prohibido. 1-2 peticiones por corrida diaria, sin login ni datos
personales. Caveat honesto: si la petición pelada deja de traer tarjetas hay que
renderizar con navegador (dos navegaciones), y eso sube el costo de la corrida.

Anti-bot: detector estructural (marcador de WAF/Cloudflare **y** cero tarjetas),
nunca por marcador solo — lección de L4.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

import structlog
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import (
    BROWSER_UA,
    clean_text,
    fetch_httpx_text,
    parse_date_text,
    render_page_html,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "wazoku-innocentive"
# El documento cita www.wazoku.com/innocentive/ (marketing). El listado real de
# retos es este; ver docstring.
BASE_URL = "https://www.innocentive.com/challenges/"
ENTITY = "InnoCentive (Wazoku)"
COUNTRY = "International"
ALLOWED_DOMAINS = ("innocentive.com", "www.innocentive.com")
CATEGORIES = ["innovation", "open-innovation", "challenges"]

DETAIL_PREFIX = "https://www.innocentive.com/challenges/"
# Rutas del propio sitio que cuelgan del prefijo del listado.
LISTING_PATHS = {"/challenges", "/challenges/", "/challenges/faq", "/challenges/faq/"}

MAX_PAGES = 2
MAX_CANDIDATES = 80

CHALLENGE_MARKERS = (
    "just a moment",
    "attention required",
    "cf-browser-verification",
    "challenge-platform",
    "enable javascript and cookies to continue",
    "captcha-delivery",
    "access denied",
)

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = "(close date unknown — verify on the challenge page)"

# ``7th Dec 2026`` → ``7 Dec 2026`` (el helper compartido no parsea ordinales).
_ORDINAL_RE = re.compile(r"\b(\d{1,2})(st|nd|rd|th)\b", re.IGNORECASE)
# El valor se acota a la fecha: la tarjeta concatena "… Award: $20,000 View
# Challenge" en el mismo texto y capturar de más rompe el parseo.
_DATE_VALUE = (
    r"\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}"
    r"|[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4}"
    r"|\d{1,2}[/-]\d{1,2}[/-]\d{4}"
)
_CLOSING_RE = re.compile(rf"Closing date:?\s*({_DATE_VALUE})", re.IGNORECASE)
_AWARD_RE = re.compile(r"Award:?\s*\$?\s*([\d.,]+)", re.IGNORECASE)


def page_url(page: int, base_url: str | None = None) -> str:
    """URL de una página del listado (la 1 es el path pelado, como el sitio)."""
    base = (base_url or BASE_URL).rstrip("/") + "/"
    return base if page <= 1 else f"{base}page/{page}/"


def is_detail_url(url: str) -> bool:
    parsed = urlparse(url or "")
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    if not parsed.path.startswith("/challenges/"):
        return False
    return parsed.path not in LISTING_PATHS and not parsed.path.startswith("/challenges/page/")


def count_cards(content: str) -> int:
    """Number of challenge cards in a listing fragment (0 for a shell)."""
    if not (content or "").strip():
        return 0
    tree = HTMLParser(content)
    count = 0
    for anchor in tree.css(f'a[href^="{DETAIL_PREFIX}"]'):
        if is_detail_url(anchor.attributes.get("href") or ""):
            count += 1
    return count


def is_challenge_page(content: str) -> bool:
    """True when *content* is an anti-bot shell, not the challenge listing."""
    text = content or ""
    lowered = text.lower()
    if not any(marker in lowered for marker in CHALLENGE_MARKERS):
        return False
    return count_cards(text) == 0


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    if "close date unknown" not in (candidate.summary or "").lower():
        candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}".strip()
    return candidate


def _node_text(node) -> str:
    return clean_text(node.text()) if node is not None else ""


def parse_closing_date(text: str):
    """``Closing date: 7th Dec 2026`` → datetime (None si no hay fecha legible)."""
    normalized = _ORDINAL_RE.sub(r"\1", text or "")
    match = _CLOSING_RE.search(normalized)
    if match:
        parsed = parse_date_text(match.group(1))
        if parsed is not None:
            return parsed
    return parse_date_text(normalized)


def parse_card(card) -> OpportunityCandidate | None:
    """Candidate for one challenge card node, or ``None`` when it is noise."""
    title_node = card.css_first("p.text-lg")
    detail_anchor = card.css_first(f'a[href^="{DETAIL_PREFIX}"]')
    href = clean_text(detail_anchor.attributes.get("href")) if detail_anchor is not None else ""
    title = _node_text(title_node) or _node_text(detail_anchor)
    if not title or not href or not is_detail_url(href):
        return None
    text = _node_text(card)
    close_date = parse_closing_date(text)
    award = _AWARD_RE.search(text)
    summary_parts = [
        part
        for part in (
            f"Award: ${award.group(1)}" if award else "",
            clean_text(text)[:300],
        )
        if part
    ]
    candidate = OpportunityCandidate(
        title=title[:200],
        entity=ENTITY,
        country=COUNTRY,
        official_url=href.split("#")[0].split("?")[0],
        language="en",
        summary=" — ".join(summary_parts)[:700] or title,
        categories=list(CATEGORIES),
        topics=[SOURCE_KEY],
        raw_text=text[:2500] or title,
        confidence_score=0.75,
        close_date=close_date,
        funding_amount_raw=f"${award.group(1)}" if award else None,
        external_id=urlparse(href).path.rstrip("/").rsplit("/", 1)[-1],
    )
    if close_date is None:
        candidate = mark_close_unknown(candidate)
    return candidate


@register(SOURCE_KEY)
class WazokuInnocentiveConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        pages: list[str] = []
        seen_digests: set[int] = set()
        for page in range(1, MAX_PAGES + 1):
            url = page_url(page, self.base_url)
            html = await self._fetch_page(url)
            if not html:
                continue
            # El sitio devuelve la misma página 1 cuando se pide /page/N por
            # HTTP: cortar en la repetición evita duplicar y gastar presupuesto.
            digest = hash(html)
            if digest in seen_digests:
                logger.info("wazoku_innocentive_repeated_page", url=url)
                break
            seen_digests.add(digest)
            pages.append(html)
        content = "\n".join(pages) if pages else ""
        return RawSourceResult(
            source_key=self.source_key,
            url=self.base_url,
            content=content,
            content_type="text/html",
            metadata={"pages": len(pages)},
        )

    async def _fetch_page(self, url: str) -> str:
        """HTTP plano primero; si no trae tarjetas, se escala a navegador."""
        html = await self._fetch_page_httpx(url)
        if count_cards(html) > 0:
            return html
        rendered = await self._fetch_page_rendered(url)
        return rendered or html

    async def _fetch_page_rendered(self, url: str) -> str:
        """Escalada con Chromium: el sitio corta clientes con huella de curl."""
        try:
            _, content, _ = await render_page_html(
                url,
                wait_until="domcontentloaded",
                wait_selector=f'a[href^="{DETAIL_PREFIX}"]',
                wait_selector_timeout_ms=20000,
                post_wait_ms=1500,
                timeout_ms=60000,
                user_agent=BROWSER_UA,
                ignore_https_errors=True,
                content_ready=lambda html: count_cards(html) > 0,
                content_ready_timeout_ms=25000,
            )
        except Exception as exc:  # noqa: BLE001 — sin navegador (CI) se degrada
            logger.warning("wazoku_innocentive_render_unavailable", url=url, error=str(exc))
            return ""
        if content and is_challenge_page(content):
            logger.warning("wazoku_innocentive_render_still_challenge", url=url)
        return content or ""

    async def _fetch_page_httpx(self, url: str) -> str:
        """HTTP plano. Cualquier excepción se degrada a cadena vacía."""
        try:
            _, content, _ = await fetch_httpx_text(
                url,
                fallback_content_type="text/html",
                timeout_seconds=30,
                retries=1,
                playwright_fallback=False,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("wazoku_innocentive_httpx_unavailable", url=url, error=str(exc))
            return ""
        return content or ""

    def parse_html(self, html: str, page_url_: str = BASE_URL) -> list[OpportunityCandidate]:
        """Parse sincrónico y testeable del listado (sin red)."""
        if is_challenge_page(html):
            logger.warning("wazoku_innocentive_challenge_page", url=page_url_)
            return []
        tree = HTMLParser(html)
        candidates: list[OpportunityCandidate] = []
        seen: set[str] = set()
        for card in tree.css("div.rounded-lg.border.shadow-lg"):
            candidate = parse_card(card)
            if candidate is None or candidate.official_url in seen:
                continue
            seen.add(candidate.official_url)
            candidates.append(candidate)
            if len(candidates) >= MAX_CANDIDATES:
                break
        return thin_fill_candidates(candidates)

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_html(raw.content, raw.url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not an InnoCentive challenge page")
        return ValidationResult(ok=True)
