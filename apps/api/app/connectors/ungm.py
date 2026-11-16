"""UNGM (United Nations Global Marketplace) notice connector.

Fuente: ``https://www.ungm.org/public/Notice`` — el HTML servido es un shell con
el formulario de filtros: las licitaciones llegan por AJAX (verificado en vivo,
2026-11-16, con captura de red del navegador; no hay RSS ni API JSON publicada,
la única "API" es el endpoint interno del propio buscador).

Contrato verificado
-------------------
1. ``GET /public/Notice`` → HTML (143-148 KB) con
   ``<input name="__RequestVerificationToken" value=…>`` y la cookie
   homónima (antiforgery de ASP.NET MVC). El POST sin esa cookie responde
   ``400 Bad Request`` con cuerpo de 11 bytes; con ella responde ``200``.
2. ``POST /Public/Notice/Search`` con el JSON que arma el propio buscador
   (``PageIndex``, ``PageSize``, ``PublishedTo``, ``DeadlineFrom``,
   ``SortField``, ``IsActive``…). La respuesta es un **fragmento HTML** (no
   JSON) con una fila ``div[role=row][data-noticeid]`` por licitación.
   ``PageSize`` sólo acepta el valor por defecto 15: 16, 20, 30, 50 y 100
   devuelven ``400`` (medido), por eso se piden 2 páginas de 15.
3. El endpoint exige además los headers ``sec-ch-ua*`` y
   ``X-Requested-With: XMLHttpRequest``; sin ellos también responde 400.

Orden de columnas de cada fila (estructura verificada, no por texto):
``[Express Interest] | resultTitle | .deadline | publicación | resultAgency |
tipo de aviso | referencia (data-description="Reference") | país``.

Acceso y política: ``robots.txt`` es legible (``200 text/plain``) y **no**
prohíbe ``/public/Notice`` ni ``/Public/Notice/Search`` (sólo ``/Content/``,
``/Scripts/``, ``/Images/``, ``/UNUser/Documents/``, ``/Publications/`` y los
errores genéricos). El listado es público y no requiere login. No se usa
navegador: HTTP plano alcanza, así que CI no depende de Chromium.

Anti-bot: el detector es estructural (marcador de WAF **y** cero enlaces de
detalle), nunca sólo por marcador — el WAF inyecta su script también en la
página buena (aprendizaje de CAF, ver ``caf.py``).
"""

from __future__ import annotations

import re
from datetime import date, datetime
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

SOURCE_KEY = "ungm-notices"
BASE_URL = "https://www.ungm.org/public/Notice"
SEARCH_URL = "https://www.ungm.org/Public/Notice/Search"
ENTITY = "United Nations"
DEFAULT_COUNTRY = "International"
ALLOWED_DOMAINS = ("ungm.org", "www.ungm.org")
CATEGORIES = ["procurement", "united-nations", "tenders"]

# El buscador sólo acepta su PageSize por defecto (15): cualquier otro valor
# devuelve 400. Dos páginas es el presupuesto de este conector.
PAGE_SIZE = 15
MAX_PAGES = 2
MAX_CANDIDATES = PAGE_SIZE * MAX_PAGES

# Ficha de aviso: /Public/Notice/<id>. El listado (/public/Notice), el alta de
# proveedor y el servicio de alertas viven fuera de este path.
DETAIL_PATH_RE = re.compile(r"^/Public/Notice/\d+/?$", re.IGNORECASE)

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

_TOKEN_RE = re.compile(r'name="__RequestVerificationToken"[^>]*value="([^"]+)"', re.IGNORECASE)
# Fecha con mes abreviado tal como la sirve el buscador: "16-Nov-2026 10:00".
_MONTH_ABBREV_RE = re.compile(r"(\d{1,2})[-\s]([A-Za-z]{3})[a-z]*[-\s](\d{4})", re.IGNORECASE)

MONTH_ABBREVIATIONS = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)


def _has_detail_link(content: str) -> bool:
    """True when *content* carries at least one notice detail link.

    Parsed with the real HTML parser (not a quote-sensitive regex): the
    listing serves ``href='/Public/Notice/<id>'`` with single quotes, so a
    ``href="…"`` regex reported zero links and turned the good page into a
    false challenge.
    """
    for anchor in HTMLParser(content or "").css("a[href]"):
        href = (anchor.attributes.get("href") or "").strip()
        if not href or href.startswith(("#", "mailto:", "javascript:")):
            continue
        path = urlparse(href).path if href.startswith("http") else href.split("?")[0]
        if DETAIL_PATH_RE.match(path):
            return True
    return False


def is_challenge_page(content: str) -> bool:
    """True when *content* is an anti-bot shell, not a notice listing.

    Structural on purpose: a WAF marker alone proves nothing (the script is
    injected into good pages too). The challenge is the response that carries
    the marker **and** no notice detail link.
    """
    text = content or ""
    lowered = text.lower()
    if not any(marker in lowered for marker in CHALLENGE_MARKERS):
        return False
    return not _has_detail_link(text)


def extract_antiforgery_token(html: str) -> str | None:
    """Return the ASP.NET antiforgery token embedded in the listing page."""
    match = _TOKEN_RE.search(html or "")
    return match.group(1) if match else None


def ungm_search_date(value: date) -> str:
    """Format a date as UNGM expects it: ``16-Nov-2026`` (English months).

    Built from a fixed month table instead of ``strftime("%b")`` so the payload
    does not depend on the process locale.
    """
    return f"{value.day:02d}-{MONTH_ABBREVIATIONS[value.month - 1]}-{value.year}"


def search_payload(page_index: int, today: date) -> dict[str, object]:
    """JSON body the public search widget sends (mirrored, not invented)."""
    today_value = ungm_search_date(today)
    return {
        "PageIndex": page_index,
        "PageSize": PAGE_SIZE,
        "Title": "",
        "Description": "",
        "Reference": "",
        "PublishedFrom": "",
        "PublishedTo": today_value,
        "DeadlineFrom": today_value,
        "DeadlineTo": "",
        "Countries": [],
        "Agencies": [],
        "UNSPSCs": [],
        "NoticeTypes": [],
        "SortField": "Deadline",
        "SortAscending": True,
        "isPicker": False,
        "IsSustainable": False,
        "IsActive": True,
        "NoticeDisplayType": None,
        "TypeOfCompetitions": [],
    }


def search_headers(token: str) -> dict[str, str]:
    """Headers the endpoint requires (client hints + antiforgery + XHR)."""
    return {
        "accept": "*/*",
        "content-type": "application/json",
        "referer": BASE_URL,
        "x-requested-with": "XMLHttpRequest",
        "requestverificationtoken": token,
        "sec-ch-ua-platform": '"Linux"',
        "sec-ch-ua": '"Chromium";v="122", "Not(A:Brand";v="24"',
        "sec-ch-ua-mobile": "?0",
    }


def is_detail_url(url: str) -> bool:
    """True when *url* is a UNGM notice detail page."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return bool(DETAIL_PATH_RE.match(parsed.path))


def parse_month_abbrev_date(text: str | None) -> datetime | None:
    """Parse the DD-Mon-YYYY date token inside *text* (locale-independent)."""
    match = _MONTH_ABBREV_RE.search(clean_text(text))
    if not match:
        return None
    months = {name.lower(): index for index, name in enumerate(MONTH_ABBREVIATIONS, start=1)}
    month = months.get(match.group(2).lower()[:3])
    if month is None:
        return None
    try:
        return datetime(int(match.group(3)), month, int(match.group(1)))
    except ValueError:
        return None


def _close_date(text: str) -> datetime | None:
    """Shared helper first, then the DD-Mon-YYYY token this site serves."""
    return extract_close_date(text) or parse_month_abbrev_date(text)


def _open_date(text: str) -> datetime | None:
    return extract_open_date(text) or parse_month_abbrev_date(text)


def _node_text(node) -> str:
    return clean_text(node.text()) if node is not None else ""


def notice_rows(html: str) -> int:
    """Count result rows in a search fragment (0 for a challenge/empty page)."""
    if not (html or "").strip():
        return 0
    return len(
        [row for row in HTMLParser(html).css(".tableRow") if row.attributes.get("data-noticeid")]
    )


@register(SOURCE_KEY)
class UngmNoticesConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL
    SEARCH_URL = SEARCH_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        _, listing_html, _ = await fetch_httpx_text(
            self.base_url,
            fallback_content_type="text/html",
            timeout_seconds=30,
            retries=1,
            playwright_fallback=False,
        )
        token = extract_antiforgery_token(listing_html)
        if not token:
            # Sin token no hay forma de pedir el listado: se devuelve lo que
            # llegó (shell/challenge) y ``parse`` lo descarta con log.
            logger.warning("ungm_notices_antiforgery_token_missing", url=self.base_url)
            return RawSourceResult(
                source_key=self.source_key,
                url=self.base_url,
                content=listing_html,
                content_type="text/html",
                metadata={"pages": 0},
            )
        fragments: list[str] = []
        for page_index in range(MAX_PAGES):
            # El cliente httpx compartido conserva la cookie del antiforgery
            # entre esta llamada y la del GET: el POST la necesita.
            _, fragment, _ = await fetch_httpx_text(
                self.SEARCH_URL,
                method="POST",
                payload=search_payload(page_index, date.today()),
                headers=search_headers(token),
                fallback_content_type="text/html",
                timeout_seconds=30,
                retries=1,
                playwright_fallback=False,
            )
            if is_challenge_page(fragment):
                logger.warning("ungm_notices_search_challenge", page=page_index)
                break
            rows = notice_rows(fragment)
            if rows == 0:
                logger.warning("ungm_notices_search_empty", page=page_index)
                break
            fragments.append(fragment)
            if rows < PAGE_SIZE:
                break
        content = "\n".join(fragments) if fragments else listing_html
        return RawSourceResult(
            source_key=self.source_key,
            url=self.base_url,
            content=content,
            content_type="text/html",
            metadata={"pages": len(fragments)},
        )

    def parse_html(self, html: str, page_url: str) -> list[OpportunityCandidate]:
        """Parse sincrónico y testeable del fragmento de resultados (sin red)."""
        if is_challenge_page(html):
            logger.warning("ungm_notices_challenge_page", url=page_url)
            return []
        tree = HTMLParser(html)
        candidates: list[OpportunityCandidate] = []
        seen: set[str] = set()
        for row in tree.css(".tableRow"):
            notice_id = (row.attributes.get("data-noticeid") or "").strip()
            if not notice_id or notice_id in seen:
                continue
            title_node = row.css_first(".resultTitle .ungm-title")
            link_node = row.css_first(".resultTitle a[href]")
            if title_node is None or link_node is None:
                continue
            href = (link_node.attributes.get("href") or "").strip()
            if not href:
                continue
            official_url = urljoin(page_url, href)
            if not is_detail_url(official_url):
                continue
            title = _node_text(title_node)
            if len(title) < 5:
                continue
            seen.add(notice_id)
            cells = row.css('[role="cell"]')
            # Índices de columna verificados: 3 = publicación, 5 = tipo de
            # aviso, 7 (última) = país.
            published_text = _node_text(cells[3]) if len(cells) > 5 else ""
            notice_type = _node_text(cells[5]) if len(cells) > 5 else ""
            country = _node_text(cells[-1]) if len(cells) >= 8 else DEFAULT_COUNTRY
            agency = _node_text(row.css_first(".resultAgency")) or ENTITY
            reference = _node_text(row.css_first('[data-description="Reference"]'))
            deadline_text = _node_text(row.css_first(".deadline"))
            close_date = _close_date(deadline_text)
            open_date = _open_date(published_text)
            summary_parts = [part for part in (notice_type, agency, country) if part]
            raw_text = " — ".join(
                part for part in (title, notice_type, agency, country, deadline_text) if part
            )
            topics = [SOURCE_KEY] + ([reference] if reference else [])
            categories = [*CATEGORIES] + ([notice_type] if notice_type else [])
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=agency,
                    country=country or DEFAULT_COUNTRY,
                    official_url=official_url,
                    language="en",
                    summary=" — ".join(summary_parts)[:700] or title,
                    categories=categories,
                    topics=topics,
                    raw_text=raw_text[:2500],
                    confidence_score=0.8,
                    open_date=open_date,
                    close_date=close_date,
                    external_id=notice_id,
                )
            )
            if len(candidates) >= MAX_CANDIDATES:
                break
        if not candidates:
            logger.warning("ungm_notices_no_candidates", url=page_url)
        return thin_fill_candidates(candidates)

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_html(raw.content, raw.url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not a UNGM notice detail page")
        return ValidationResult(ok=True)
