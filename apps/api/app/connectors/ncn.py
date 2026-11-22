"""NCN — Narodowe Centrum Nauki (National Science Centre, Poland).

Fuente: ``https://ncn.gov.pl/`` — bloque "Otwarte konkursy" de la portada: una
``<li class="call">`` por convocatoria abierta con el enlace real
``/ogloszenia/konkursy/<slug>`` y, en ``<time datetime="2026-11-24T12:00:00Z">``,
la fecha de cierre legible por máquina.

Transporte (remedido 2026-11-22): desde el host de producción, httpx plano
recibe **200** con 67.825 bytes y las 9 convocatorias abiertas con ``<time>``;
curl_cffi recibe lo mismo (67.824 bytes). Desde otra IP (workstation) httpx
recibe **403** de Imperva y curl_cffi 200: el bloqueo es de reputación/fingerprint
por IP, no del sitio. El default queda en httpx (lo medido en producción) y
``connector_config.fetch_engine = curl_cffi`` queda como escape si el WAF empieza
a bloquear la IP de producción.

Sigue siendo **una sola petición por corrida, a propósito**: ``ncn.gov.pl`` trae
las cookies ``visid_incap_*`` / ``incap_ses_*``, y pedir las fichas de detalle
multiplica el riesgo de challenge; la portada ya trae la fecha de cierre.

``robots.txt`` legible (200, 2 KB, plantilla Drupal): prohíbe ``/core/``,
``/profiles/``, ``/admin/``, ``/search/``, ``/user/*`` y ``/*/media/oembed``;
la portada y ``/ogloszenia/konkursy/`` no están cubiertas.

Fechas: el ISO del ``<time>`` se pasa a ``extract_close_date("Deadline: …")``.
Sin ``<time>`` → ``close_date=None`` con marca ``close-date-unknown``.
"""

from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import urljoin, urlparse

import structlog
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import (
    FETCH_ENGINE_HTTPX,
    clean_text,
    extract_close_date,
    fetch_httpx_text,
    resolve_fetch_engine,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "ncn-poland"
BASE_URL = "https://ncn.gov.pl/"
ENTITY = "Narodowe Centrum Nauki (NCN)"
COUNTRY = "Poland"
ALLOWED_DOMAINS = ("ncn.gov.pl",)
CATEGORIES = ["grants", "research", "poland"]

# Ficha de convocatoria: /ogloszenia/konkursy/<slug>. Las noticias
# (/aktualnosci/) y las páginas institucionales quedan fuera del path.
DETAIL_PATH_RE = re.compile(r"^/ogloszenia/konkursy/[^/]+/?$")
_ISO_DAY_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown — la portada de NCN no publica "
    "fecha para esta convocatoria; verificar en la ficha oficial]"
)

MAX_CANDIDATES = 40


def is_detail_url(url: str) -> bool:
    """True when *url* is an NCN call page under /ogloszenia/konkursy/."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return bool(DETAIL_PATH_RE.match(parsed.path))


def close_date_from_time(value: str | None) -> datetime | None:
    """Parse the ``<time datetime>`` value through ``extract_close_date``.

    The attribute is ISO (``2026-11-24T12:00:00Z``); only the date part is
    handed to the shared extractor, which keeps the decision in one place.
    """
    match = _ISO_DAY_RE.match(clean_text(value))
    if not match:
        return None
    return extract_close_date(f"Deadline: {match.group(1)}")


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit unknown-close mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


def slug_of(url: str) -> str:
    return urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]


@register(SOURCE_KEY)
class NcnPolandConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL
    # Production measured httpx 200 on 2026-11-22; curl_cffi only wins from
    # other IPs, so it stays an opt-in through connector_config.
    FETCH_ENGINE = FETCH_ENGINE_HTTPX

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and used only for the per-source fetch-engine override.
        self.base_url = base_url or BASE_URL
        self._fetch_engine, self._curl_impersonate = resolve_fetch_engine(
            kwargs.get("connector_config"), default_engine=self.FETCH_ENGINE
        )

    async def fetch(self) -> RawSourceResult:
        # Single request by design: the Incapsula session cookie makes any
        # follow-up request on the shared client answer 403 (see module docstring).
        final_url, content, content_type = await fetch_httpx_text(
            self.base_url,
            fallback_content_type="text/html",
            timeout_seconds=30,
            retries=1,
            playwright_fallback=False,
            engine=self._fetch_engine,
            impersonate=self._curl_impersonate,
        )
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=content,
            content_type=content_type,
        )

    def parse_html(self, html: str, page_url: str) -> list[OpportunityCandidate]:
        """Offline, testable parse of the "Otwarte konkursy" block."""
        tree = HTMLParser(html)
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, tuple[datetime | None, datetime | None]] = {}
        seen: set[str] = set()
        for item in tree.css("li.call, li[class*='call ']"):
            anchor = item.css_first("a[href]")
            if anchor is None:
                continue
            href = (anchor.attributes.get("href") or "").strip()
            if not href:
                continue
            official_url = urljoin(page_url, href)
            if not is_detail_url(official_url) or official_url in seen:
                continue
            title = clean_text(anchor.text())
            if len(title) < 2:
                continue
            seen.add(official_url)
            time_node = item.css_first("time")
            close_date = close_date_from_time(
                time_node.attributes.get("datetime") if time_node is not None else None
            )
            item_text = clean_text(item.text())
            authoritative[official_url] = (None, close_date)
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=ENTITY,
                    country=COUNTRY,
                    official_url=official_url,
                    summary=item_text[:700] or title,
                    categories=list(CATEGORIES),
                    topics=[SOURCE_KEY],
                    raw_text=item_text[:2500] or title,
                    confidence_score=0.75,
                    close_date=close_date,
                    external_id=slug_of(official_url),
                )
            )
            if len(candidates) >= MAX_CANDIDATES:
                break
        filled = thin_fill_candidates(candidates)
        restored: list[OpportunityCandidate] = []
        for candidate in filled:
            # `thin_fill` never decides a date this connector did not read from
            # its own date cell: a cell without a date stays None (+ mark).
            open_date, close_date = authoritative.get(candidate.official_url, (None, None))
            candidate.open_date = open_date
            candidate.close_date = close_date
            restored.append(mark_close_unknown(candidate) if close_date is None else candidate)
        return restored

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_html(raw.content, raw.url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not an NCN call page")
        return ValidationResult(ok=True)
