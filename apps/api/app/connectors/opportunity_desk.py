"""Opportunity Desk (agregador mundial) connector.

Fuente: ``https://opportunitydesk.org/`` — WordPress. Se probó el feed antes que
cualquier selector: ``GET /feed/`` (y ``/?feed=rss2``) responden ``200
application/rss+xml`` (13.958 bytes, 10 items, medido 2026-11-17), así que el
transporte es **RSS** y el conector no depende del HTML del tema.

Contrato del feed (verificado en vivo):
- ``<item>`` por oportunidad, ``<link>`` absoluto del tipo
  ``/2026/11/17/<slug>/`` y ``<pubDate>`` (que se usa como ``open_date``).
- Este feed **no** publica ``<content:encoded>``: el cierre viene en la primera
  línea de ``<description>`` como ``Deadline: December 17, 2026``, que el parse
  compartido ya resuelve. Medido: 9/10 items con cierre (el que no lo trae
  queda con ``close_date=None``, nunca inventado).

Reutiliza ``RssConnector`` para el parse y sólo añade guarda anti-bot
estructural y validación de dominio.

Política: ``robots.txt`` es legible (200 text/plain, 1.248 bytes) y **no tiene
ninguna directiva de rastreo**: sólo comentarios con *content signals*
(``search``/``ai-input``/``ai-train``). No prohíbe ningún path. Sin navegador:
HTTP plano alcanza.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from urllib.parse import urljoin, urlparse

import structlog

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import fetch_httpx_text
from app.connectors.registry import register
from app.connectors.rss import RssConnector

logger = structlog.get_logger(__name__)

SOURCE_KEY = "opportunity-desk"
BASE_URL = "https://opportunitydesk.org/"
FEED_URL = "https://opportunitydesk.org/feed/"
ENTITY = "Opportunity Desk"
COUNTRY = "International"
ALLOWED_DOMAINS = ("opportunitydesk.org", "www.opportunitydesk.org")
CATEGORIES = ["oportunidades", "becas", "internacional"]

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


def resolve_feed_url(base_url: str | None) -> str:
    """Feed URL for *base_url*: the site root resolves to its ``/feed/``."""
    candidate = (base_url or FEED_URL).strip()
    if urlparse(candidate).path in ("", "/"):
        return urljoin(candidate, "feed/")
    return candidate


def has_feed_items(content: str) -> bool:
    """True when *content* carries at least one RSS/Atom item."""
    lowered = (content or "").lower()
    return "<item" in lowered or "<entry" in lowered


def is_challenge_page(content: str) -> bool:
    """True when *content* is an anti-bot shell, not the feed (structural)."""
    text = content or ""
    lowered = text.lower()
    if not any(marker in lowered for marker in CHALLENGE_MARKERS):
        return False
    return not has_feed_items(text)


@register(SOURCE_KEY)
class OpportunityDeskConnector(RssConnector):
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
            confidence_score=0.65,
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
            logger.warning("opportunity_desk_fetch_failed", url=self.base_url, error=str(exc))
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
            logger.warning("opportunity_desk_challenge_page", url=raw.url)
            return []
        try:
            return await super().parse(raw)
        except ET.ParseError as exc:
            logger.warning("opportunity_desk_feed_unparsable", url=raw.url, error=str(exc))
            return []

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not candidate.official_url.startswith(("http://", "https://")):
            return ValidationResult(ok=False, reason="Feed item link is not absolute")
        host = (urlparse(candidate.official_url).hostname or "").lower()
        if host not in ALLOWED_DOMAINS:
            return ValidationResult(ok=False, reason="Unexpected host for Opportunity Desk item")
        return ValidationResult(ok=True)
