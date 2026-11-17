"""Devpost hackathons connector — API JSON pública del propio sitio.

El listado ``https://devpost.com/hackathons`` es una app React (151.811 bytes de
HTML con **cero** enlaces a hackatones), pero Devpost publica el mismo listado en
un endpoint JSON del **mismo host** que no exige clave ni sesión:

    GET https://devpost.com/api/hackathons?page=1&status[]=open&per_page=40

Medido en vivo (2026-11-17), sin navegador:

- ``status[]=open`` filtra a los abiertos: ``meta.total_count`` 60 (frente a
  14.367 sin filtro).
- ``per_page=40`` se respeta; ``per_page=100`` se recorta a 40 → 2 páginas.
- Cada item trae ``title``, ``url`` (``https://<hackaton>.devpost.com/``),
  ``organization_name``, ``prize_amount`` (HTML con
  ``<span data-currency-value>``), ``submission_period_dates``
  (``"Oct 30 - Dec 04, 2026"``, ``"Nov 11 - 30, 2026"``,
  ``"Nov 11, 2026 - Jan 11, 2027"``), ``themes`` e ``invite_only``.

Fechas: se parsea el **final** del rango de envío (es el cierre real) con una
normalización mínima para el caso en que el tramo derecho omite el mes
(``Nov 11 - 30, 2026`` → ``Nov 30, 2026``) y para el que omite el año. Si el
rango no se puede leer, ``close_date=None`` + marca ``close-date-unknown``; los
hackatones ``invite_only`` se descartan (no son convocatorias abiertas).

``allowed_domains``: la ficha vive en un subdominio por hackatón
(``kiroween.devpost.com``). El servicio de validación compara por host o sufijo
(``host.endswith("." + allowed)``), así que ``devpost.com`` los cubre a todos.

Política: ``robots.txt`` (198 bytes, ``200 text/plain``) dice
``User-agent: * / Disallow:`` y sólo bloquea bots concretos (BLEXBot, Omgili,
ImagesiftBot, Bytespider). ``/api/hackathons`` no está cubierto. 2 peticiones
por corrida diaria, sin login ni datos personales.

Anti-bot: Devpost no mostró bloqueo en la medición; el detector es igualmente
estructural (marcador de WAF **y** cero hackatones) para que un challenge futuro
devuelva ``[]`` en vez de candidatos basura.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from urllib.parse import urlparse

import structlog

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import (
    clean_text,
    fetch_httpx_text,
    parse_date_text,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "devpost"
BASE_URL = "https://devpost.com/"
ENDPOINT = "https://devpost.com/api/hackathons"
ENTITY = "Devpost"
COUNTRY = "International"
ALLOWED_DOMAINS = ("devpost.com", "www.devpost.com")
CATEGORIES = ["hackathons", "innovation", "software"]

PER_PAGE = 40  # per_page=100 se recorta a 40 (medido)
MAX_PAGES = 2
MAX_CANDIDATES = 80

CHALLENGE_MARKERS = (
    "just a moment",
    "attention required",
    "cf-browser-verification",
    "challenge-platform",
    "captcha-delivery",
    "request unsuccessful",
    "<!doctype html",
)

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = "(close date unknown — verify on the hackathon page)"

_MONTHS = (
    "jan",
    "feb",
    "mar",
    "apr",
    "may",
    "jun",
    "jul",
    "aug",
    "sep",
    "oct",
    "nov",
    "dec",
)
_TAG_RE = re.compile(r"<[^>]+>")


def search_url(page: int, base_url: str | None = None) -> str:
    root = (base_url or BASE_URL).rstrip("/")
    return f"{root}/api/hackathons?page={page}&status[]=open&per_page={PER_PAGE}"


def is_detail_url(url: str) -> bool:
    """True when *url* is a hackathon site hosted on a ``*.devpost.com`` subdomain.

    La ficha de un hackatón vive en su propio subdominio
    (``https://kiroween.devpost.com/``); la portada ``devpost.com`` no es una
    convocatoria.
    """
    host = (urlparse(url or "").hostname or "").lower()
    if not host or host in ALLOWED_DOMAINS:
        return False
    return host.endswith(".devpost.com")


def count_hackathons(content: str) -> int:
    """Number of hackathons in a payload (0 for a WAF page)."""
    try:
        data = json.loads(content or "")
    except (ValueError, TypeError):
        return 0
    items = data.get("hackathons") if isinstance(data, dict) else None
    return len(items) if isinstance(items, list) else 0


def is_challenge_page(content: str) -> bool:
    """True when *content* is a WAF/challenge page, not the hackathons JSON."""
    text = (content or "").strip()
    if not text:
        return False
    lowered = text[:4000].lower()
    if not any(marker in lowered for marker in CHALLENGE_MARKERS):
        return False
    return count_hackathons(text) == 0


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    if "close date unknown" not in (candidate.summary or "").lower():
        candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}".strip()
    return candidate


def _has_month(value: str) -> bool:
    lowered = value.lower()
    return any(month in lowered for month in _MONTHS)


def parse_period(text: str) -> tuple[datetime | None, datetime | None]:
    """``(open_date, close_date)`` de ``"Oct 30 - Dec 04, 2026"`` y variantes.

    Formatos medidos: ``"Oct 30 - Dec 04, 2026"`` (año sólo al final),
    ``"Nov 11 - 30, 2026"`` (mes sólo al inicio) y
    ``"Nov 11, 2026 - Jan 11, 2027"`` (año en ambos extremos). El cierre es el
    final del rango de envío, no el inicio.
    """
    value = clean_text(text)
    if not value:
        return None, None
    parts = [part.strip() for part in value.split(" - ") if part.strip()]
    if len(parts) == 1:
        return None, parse_date_text(parts[0])
    left, right = parts[0], parts[-1]
    open_date = parse_date_text(left)
    candidate = right
    if not _has_month(candidate):
        # ``Nov 11 - 30, 2026``: el tramo derecho omite el mes.
        left_words = left.replace(",", " ").split()
        month = left_words[0] if left_words else ""
        candidate = f"{month} {candidate}".strip()
    close_date = parse_date_text(candidate)
    if close_date is None:
        close_date = parse_date_text(right)
    return open_date, close_date


def _has_year(value: str) -> bool:
    return bool(re.search(r"\b(19|20)\d{2}\b", value or ""))


def _as_int(value: object) -> int:
    """Best-effort int for JSON counters (0 on garbage)."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return 0


def _prize_text(value: object) -> str:
    """``"$<span data-currency-value>100,000</span>"`` → ``"$100,000"``."""
    if not isinstance(value, str):
        return ""
    return clean_text(_TAG_RE.sub("", value))


def parse_hackathon(item: dict) -> OpportunityCandidate | None:
    """Candidate for one ``hackathons[]`` item, or ``None`` when not a call."""
    if not isinstance(item, dict):
        return None
    if item.get("invite_only") is True:
        return None
    title = clean_text(item.get("title"))
    url = clean_text(item.get("url"))
    if not title or not is_detail_url(url):
        return None
    open_date, close_date = parse_period(item.get("submission_period_dates") or "")
    organization = clean_text(item.get("organization_name"))
    prize = _prize_text(item.get("prize_amount"))
    themes = [
        clean_text(theme.get("name"))
        for theme in (item.get("themes") or [])
        if isinstance(theme, dict) and clean_text(theme.get("name"))
    ]
    time_left = clean_text(item.get("time_left_to_submission"))
    summary_parts = [
        part
        for part in (
            f"Prize: {prize}" if prize else "",
            time_left,
            f"Themes: {', '.join(themes[:4])}" if themes else "",
            f"Period: {clean_text(item.get('submission_period_dates'))}",
        )
        if part
    ]
    # El id del hackatón es estable; el host queda como respaldo legible.
    external_id = str(item.get("id")) if item.get("id") is not None else urlparse(url).hostname
    candidate = OpportunityCandidate(
        title=title[:200],
        entity=organization or ENTITY,
        country=COUNTRY,
        official_url=url,
        language="en",
        summary=" — ".join(summary_parts)[:700] or title,
        categories=list(CATEGORIES) + themes[:4],
        topics=[SOURCE_KEY],
        raw_text=" — ".join(part for part in (title, organization, prize) if part)[:2500],
        confidence_score=0.75,
        open_date=open_date,
        close_date=close_date,
        funding_amount_raw=prize or None,
        external_id=external_id,
    )
    if close_date is None:
        candidate = mark_close_unknown(candidate)
    return candidate


@register(SOURCE_KEY)
class DevpostConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        """Fetch every open-hackathon page and merge them into one payload."""
        merged: list[object] = []
        total = 0
        pages = 0
        first_url = search_url(1, self.base_url)
        for page in range(1, MAX_PAGES + 1):
            final_url, content, _ = await fetch_httpx_text(
                search_url(page, self.base_url),
                headers={"Accept": "application/json"},
                fallback_content_type="application/json",
                timeout_seconds=30,
                retries=1,
                playwright_fallback=False,
            )
            if is_challenge_page(content):
                logger.warning("devpost_challenge_page", url=final_url)
                continue
            try:
                data = json.loads(content)
            except (ValueError, TypeError):
                logger.warning("devpost_invalid_json", url=final_url)
                continue
            items = data.get("hackathons") if isinstance(data, dict) else None
            if not isinstance(items, list) or not items:
                continue
            pages += 1
            raw_meta = data.get("meta")
            meta: dict = raw_meta if isinstance(raw_meta, dict) else {}
            total = _as_int(meta.get("total_count")) or total
            merged.extend(items)
        return RawSourceResult(
            source_key=self.source_key,
            url=first_url,
            content=json.dumps({"hackathons": merged, "meta": {"total_count": total}}),
            content_type="application/json",
            metadata={"pages": pages, "count": total},
        )

    def parse_payload(self, payload: str) -> list[OpportunityCandidate]:
        """Parse sincrónico y testeable del JSON de hackatones (sin red)."""
        if is_challenge_page(payload):
            logger.warning("devpost_challenge_page", url=ENDPOINT)
            return []
        try:
            data = json.loads(payload)
        except (ValueError, TypeError):
            logger.warning("devpost_invalid_json", url=ENDPOINT)
            return []
        items = data.get("hackathons") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return []
        candidates: list[OpportunityCandidate] = []
        seen: set[str] = set()
        for item in items:
            candidate = parse_hackathon(item)
            if candidate is None or candidate.official_url in seen:
                continue
            seen.add(candidate.official_url)
            candidates.append(candidate)
            if len(candidates) >= MAX_CANDIDATES:
                break
        return thin_fill_candidates(candidates)

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_payload(raw.content)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not a Devpost hackathon site")
        return ValidationResult(ok=True)
