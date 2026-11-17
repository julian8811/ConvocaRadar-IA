"""Terra Viva Grants (agregador mundial de fondos) connector.

Fuente: ``https://www.terravivagrants.org/`` — WordPress. Antes de escribir
selectores se probó el feed: ``GET /feed/`` responde ``200
application/rss+xml`` (31.858 bytes, 10 items, medido 2026-11-17), así que el
transporte es **RSS** y el conector no toca el HTML del tema (que cambia con
cada rediseño).

Contrato del feed (verificado en vivo):
- ``<item>`` por convocatoria, con ``<link>`` absoluto a la ficha del propio
  dominio y ``<pubDate>`` (que se usa como ``open_date``).
- El cierre **no** está en ``<description>`` sino en ``<content:encoded>``, en
  prosa: ``… the deadline is 15 November 2026.``. Por eso, cuando el parse
  compartido no encuentra fecha, se reintenta con el texto completo del item
  (``extract_close_date``). Medido: 10/10 items con cierre.

Reutiliza ``RssConnector`` para el parse (mismo contrato de candidato que el
resto de fuentes RSS) y sólo añade: guarda anti-bot estructural, el cierre
desde ``content:encoded`` y la validación de dominio.

Política: ``robots.txt`` es legible (200 text/plain, 329 bytes) y sólo prohíbe
``/wp-content/uploads/wc-logs/``, ``/wp-content/uploads/woocommerce_*``,
``/*?add-to-cart=`` y ``/wp-admin/`` (con ``Allow: /wp-admin/admin-ajax.php``).
``/feed/`` no está cubierto. Sin navegador: HTTP plano alcanza.

Anti-bot: detector estructural (marcador de WAF **y** cero ``<item>``), nunca
por marcador solo — lección de L4.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from urllib.parse import urljoin, urlparse

import structlog

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import clean_text, extract_close_date, fetch_httpx_text
from app.connectors.registry import register
from app.connectors.rss import RssConnector

logger = structlog.get_logger(__name__)

SOURCE_KEY = "terra-viva-grants"
BASE_URL = "https://www.terravivagrants.org/"
FEED_URL = "https://www.terravivagrants.org/feed/"
ENTITY = "Terra Viva Grants"
COUNTRY = "International"
ALLOWED_DOMAINS = ("terravivagrants.org", "www.terravivagrants.org")
CATEGORIES = ["grants", "funding", "international"]

CONTENT_NS = "{http://purl.org/rss/1.0/modules/content/}encoded"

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

_TAG_RE = re.compile(r"<[^>]+>")


def resolve_feed_url(base_url: str | None) -> str:
    """Feed URL for *base_url*: the site root resolves to its ``/feed/``.

    El seed guarda la URL del feed (convención del repo para fuentes RSS), pero
    también se acepta la portada: sin esta normalización el fetch pediría el
    HTML del tema y no el feed.
    """
    candidate = (base_url or FEED_URL).strip()
    if urlparse(candidate).path in ("", "/"):
        return urljoin(candidate, "feed/")
    return candidate


def has_feed_items(content: str) -> bool:
    """True when *content* carries at least one RSS/Atom item."""
    lowered = (content or "").lower()
    return "<item" in lowered or "<entry" in lowered


def is_challenge_page(content: str) -> bool:
    """True when *content* is an anti-bot shell, not the feed.

    Structural on purpose: a WAF marker alone proves nothing (the script can
    be injected into good pages); the challenge is the response that carries
    the marker **and** no feed item.
    """
    text = content or ""
    lowered = text.lower()
    if not any(marker in lowered for marker in CHALLENGE_MARKERS):
        return False
    return not has_feed_items(text)


def strip_tags(value: str | None) -> str:
    return clean_text(_TAG_RE.sub(" ", value or ""))


def item_texts(content: str) -> dict[str, str]:
    """Map each item link to its full text (``content:encoded`` preferred)."""
    texts: dict[str, str] = {}
    try:
        root = ET.fromstring((content or "").encode("utf-8"))
    except ET.ParseError:
        return texts
    for item in root.findall(".//item"):
        link = clean_text(item.findtext("link"))
        if not link:
            continue
        raw = item.findtext(CONTENT_NS) or item.findtext("description") or ""
        texts[link] = strip_tags(raw)
    return texts


@register(SOURCE_KEY)
class TerraVivaGrantsConnector(RssConnector):
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL
    FEED_URL = FEED_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        super().__init__(
            SOURCE_KEY,
            resolve_feed_url(base_url),
            entity=ENTITY,
            country=COUNTRY,
            categories=list(CATEGORIES),
            topics=[SOURCE_KEY],
            confidence_score=0.7,
        )

    async def fetch(self) -> RawSourceResult:
        try:
            final_url, content, content_type = await fetch_httpx_text(
                self.base_url,
                fallback_content_type="application/rss+xml",
                timeout_seconds=40,
                retries=1,
                playwright_fallback=False,
            )
        except Exception as exc:
            logger.warning("terra_viva_fetch_failed", url=self.base_url, error=str(exc))
            return RawSourceResult(
                source_key=self.source_key,
                url=self.base_url,
                content="",
                content_type="application/rss+xml",
            )
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url or self.base_url,
            content=content,
            content_type=content_type,
        )

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        if is_challenge_page(raw.content or ""):
            logger.warning("terra_viva_challenge_page", url=raw.url)
            return []
        try:
            candidates = await super().parse(raw)
        except ET.ParseError as exc:
            logger.warning("terra_viva_feed_unparsable", url=raw.url, error=str(exc))
            return []
        # El cierre vive en content:encoded, no en description.
        texts = item_texts(raw.content or "")
        for candidate in candidates:
            if candidate.close_date is not None:
                continue
            text = texts.get(candidate.official_url)
            if text:
                candidate.close_date = extract_close_date(text)
        return candidates

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not candidate.official_url.startswith(("http://", "https://")):
            return ValidationResult(ok=False, reason="Feed item link is not absolute")
        host = (
            candidate.official_url.split("/")[2].lower() if "//" in candidate.official_url else ""
        )
        if host not in ALLOWED_DOMAINS:
            return ValidationResult(ok=False, reason="Unexpected host for Terra Viva feed item")
        return ValidationResult(ok=True)
