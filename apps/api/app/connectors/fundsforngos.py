"""fundsforNGOs (agregador mundial de subvenciones) connector.

Fuente: ``https://www.fundsforngos.org/`` — WordPress. Antes de escribir
selectores se probó el feed: ``GET /feed/`` responde ``200
application/rss+xml`` (49.449 bytes, 25 items, medido 2026-11-17), así que el
transporte es **RSS**. La portada, en cambio, está detrás de un *managed
challenge* de Cloudflare: ``GET /`` devuelve ``403`` con ``<title>Just a
moment...</title>`` a HTTP plano (5.592 bytes) **y a Chromium headless real**
(44.780 bytes, título "Just a moment...", 2 enlaces) — es el mismo veredicto que
dejó a ADB fuera (L9) para el HTML. El feed no está bloqueado, así que la fuente
sí se puede integrar por RSS hoy; si Cloudflare empieza a servir el challenge
también en ``/feed/``, el detector estructural devuelve 0 candidatos (nunca
basura) y la fuente deja de aportar en vez de romper la corrida.

Ruido del feed (medido): el sitio publica artículos editoriales
"*A Sample Grant Proposal on …*" bajo ``/all-proposals/`` (10 de los 25 items
del feed) mezclados con las convocatorias. Se descartan por path (marcador
estructural) **y** por título, para que el catálogo no se llene de plantillas
de ejemplo.

Reutiliza ``RssConnector`` para el parse; añade guarda anti-bot estructural,
filtro de ruido editorial y validación de dominio.

Política: ``robots.txt`` **no es legible** — Cloudflare devuelve el challenge
(``403``, HTML) tanto en ``/robots.txt`` como en la portada, así que la política
de rastreo no es verificable por máquina. Se asume el feed público de
sindicación (su función es exactamente ser consumido por lectores RSS) con una
petición diaria; queda documentado como caveat, igual que el de CAF (L4).
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from urllib.parse import urljoin, urlparse

import structlog

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import fetch_httpx_text
from app.connectors.registry import register
from app.connectors.rss import RssConnector

logger = structlog.get_logger(__name__)

SOURCE_KEY = "fundsforngos"
BASE_URL = "https://www.fundsforngos.org/"
FEED_URL = "https://www.fundsforngos.org/feed/"
ENTITY = "fundsforNGOs"
COUNTRY = "International"
ALLOWED_DOMAINS = ("fundsforngos.org", "www.fundsforngos.org")
CATEGORIES = ["grants", "ong", "internacional"]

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

# Sección de artículos editoriales (plantillas de ejemplo), no de convocatorias.
NOISE_PATH_PREFIX = "/all-proposals/"
NOISE_TITLE_RE = re.compile(r"^\s*a\s+sample\s+grant\s+proposal\b", re.IGNORECASE)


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


def is_editorial_sample(candidate: OpportunityCandidate) -> bool:
    """True when the item is a "sample grant proposal" article, not a call."""
    path = urlparse(candidate.official_url or "").path
    if path.startswith(NOISE_PATH_PREFIX):
        return True
    return bool(NOISE_TITLE_RE.match(candidate.title or ""))


@register(SOURCE_KEY)
class FundsForNgosConnector(RssConnector):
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
            logger.warning("fundsforngos_fetch_failed", url=self.base_url, error=str(exc))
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
            logger.warning("fundsforngos_challenge_page", url=raw.url)
            return []
        try:
            candidates = await super().parse(raw)
        except ET.ParseError as exc:
            logger.warning("fundsforngos_feed_unparsable", url=raw.url, error=str(exc))
            return []
        kept = [candidate for candidate in candidates if not is_editorial_sample(candidate)]
        dropped = len(candidates) - len(kept)
        if dropped:
            logger.info("fundsforngos_editorial_samples_dropped", count=dropped, url=raw.url)
        return kept

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not candidate.official_url.startswith(("http://", "https://")):
            return ValidationResult(ok=False, reason="Feed item link is not absolute")
        host = (urlparse(candidate.official_url).hostname or "").lower()
        if host not in ALLOWED_DOMAINS:
            return ValidationResult(ok=False, reason="Unexpected host for fundsforNGOs item")
        if is_editorial_sample(candidate):
            return ValidationResult(ok=False, reason="Item is a sample grant proposal article")
        return ValidationResult(ok=True)
