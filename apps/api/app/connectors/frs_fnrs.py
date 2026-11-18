"""F.R.S.-FNRS — Fonds de la Recherche Scientifique (Belgium, Wallonia).

Fuente: ``https://www.frs-fnrs.be/fr/financements`` — vista Drupal ("Appels et
Financements") con una tarjeta ``div.node--type-financing`` por convocatoria.
Cada tarjeta trae el título (``h2.financing-teaser__title``), el enlace a la
ficha (``li.node-readmore a``), la insignia de estado
(``a.badge__status-*``: ``upcoming`` / ``in_progress`` / ``closed``) y una tabla
de datos con ``<dt>Ouverture</dt>`` y ``<dt>Clôture</dt>``, cada una con un
``<time datetime="2026-12-01T13:00:00Z">`` legible por máquina.

Transporte (verificado en vivo, 2026-11-17): la vista acepta los filtros
expuestos del propio formulario, así que el conector pide **dos** páginas —
``?field_publication_status[in_progress]=in_progress`` (200, 188,8 KB, 10
tarjetas) y ``?...=upcoming`` (llamadas anunciadas)— en vez de recorrer las 115
entradas del archivo. Cada tarjeta ya publica apertura y cierre, así que no se
pide ninguna ficha de detalle: dos peticiones por corrida.

``robots.txt`` legible (200, 1,3 KB, plantilla Drupal): ``Crawl-delay: 10`` y
``Disallow`` de ``/core/``, ``/profiles/``, ``/admin/``, ``/search/``,
``/user/…``, ``/*print=1``, ``/*tags[`` …; ``/fr/financements`` y el query de
estado no están cubiertos. La política se respeta manteniendo la corrida en dos
peticiones; el conector no encadena fichas.

Fechas: ``Clôture`` alimenta ``close_date`` y ``Ouverture`` ``open_date``. Sin
``<dt>Clôture</dt>`` el candidato sale con ``close_date=None`` y la marca
``close-date-unknown``: nunca se promueve la apertura a cierre.
"""

from __future__ import annotations

import re
from datetime import datetime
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

SOURCE_KEY = "frs-fnrs-belgium"
BASE_URL = "https://www.frs-fnrs.be/fr/financements"
ENTITY = "Fonds de la Recherche Scientifique (F.R.S.-FNRS)"
COUNTRY = "Belgium"
ALLOWED_DOMAINS = ("frs-fnrs.be", "www.frs-fnrs.be")
CATEGORIES = ["grants", "research", "belgium"]

# Páginas de la vista que el conector pide (filtro expuesto "Statuts"). Son dos
# peticiones por corrida, tal como exige el Crawl-delay del robots.txt.
LISTING_URLS = (
    BASE_URL + "?field_publication_status%5Bin_progress%5D=in_progress",
    BASE_URL + "?field_publication_status%5Bupcoming%5D=upcoming",
)

# Ficha de convocatoria: /fr/financements/<slug>. Las cuatro familias con ancla
# (/fr/financements/chercheur-doctorant#asp, …) son páginas de programa, no
# convocatorias, y quedan fuera aunque el path las acepte.
DETAIL_PATH_RE = re.compile(r"^/fr/financements/[^/]+$")
FAMILY_SLUGS = frozenset(
    {"chercheur-doctorant", "chercheur-postdoc", "credits-et-projets", "diffusion-et-echanges"}
)

_ISO_DAY_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown -- la tarjeta de FNRS no publica "
    "fecha de cierre; verificar en la ficha oficial]"
)

MAX_CANDIDATES = 60


def is_detail_url(url: str) -> bool:
    """True when *url* is an FNRS call sheet under /fr/financements/."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    if not DETAIL_PATH_RE.match(parsed.path):
        return False
    return parsed.path.rstrip("/").rsplit("/", 1)[-1] not in FAMILY_SLUGS


def iso_day(value: str | None) -> str | None:
    match = _ISO_DAY_RE.match(clean_text(value or ""))
    return match.group(1) if match else None


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit unknown-close mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


def slug_of(url: str) -> str:
    return urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]


def card_dates(card) -> tuple[datetime | None, datetime | None]:
    """Read ``<dt>Ouverture</dt>`` / ``<dt>Clôture</dt>`` date pairs of a card.

    Only the labelled rows are used: the card also carries "Périodicité" and
    "Catégorie" cells, and an unlabelled ``<time>`` would be a guess.
    """
    open_date: datetime | None = None
    close_date: datetime | None = None
    for row in card.css("dl"):
        label_node = row.css_first("dt")
        if label_node is None:
            continue
        label = clean_text(label_node.text()).lower()
        time_node = row.css_first("time[datetime]")
        if time_node is None:
            continue
        day = iso_day(time_node.attributes.get("datetime"))
        if not day:
            continue
        if label.startswith("ouverture"):
            open_date = extract_open_date(f"Opening date: {day}")
        elif label.startswith("clôture") or label.startswith("cloture"):
            close_date = extract_close_date(f"Deadline: {day}")
    return open_date, close_date


def card_status(card) -> str:
    node = card.css_first(
        "a.badge__status-upcoming, a.badge__status-in_progress, a.badge__status-closed"
    )
    cls = (node.attributes.get("class") or "") if node is not None else ""
    if "status-closed" in cls:
        return "closed"
    if "status-upcoming" in cls:
        return "upcoming"
    if "status-in_progress" in cls:
        return "in_progress"
    return ""


def card_link(card):
    """Return the node holding the ficha link of a teaser card, or ``None``.

    La tarjeta trae primero las insignias (``a.badge``), que enlazan al listado
    filtrado y no a la convocatoria; el enlace real está en ``li.node-readmore``.
    """
    anchor = card.css_first("li.node-readmore a[href]")
    if anchor is not None and is_detail_url(
        urljoin("https://www.frs-fnrs.be", anchor.attributes.get("href") or "")
    ):
        return anchor
    for candidate in card.css("a[href]"):
        if is_detail_url(
            urljoin("https://www.frs-fnrs.be", candidate.attributes.get("href") or "")
        ):
            return candidate
    return None


@register(SOURCE_KEY)
class FrsFnrsBelgiumConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        # Two requests, by design: the exposed "Statuts" filter already limits the
        # view to open/announced calls, and the card carries both dates.
        pages: list[str] = []
        first_url = LISTING_URLS[0]
        for url in LISTING_URLS:
            try:
                final_url, html, _ = await fetch_httpx_text(
                    url,
                    fallback_content_type="text/html",
                    timeout_seconds=30,
                    retries=1,
                    playwright_fallback=False,
                )
            except Exception as exc:  # one dead listing never sinks the run
                logger.warning("frs_fnrs_listing_failed", url=url, error=str(exc))
                continue
            first_url = first_url if first_url != url else final_url
            pages.append(html)
        return RawSourceResult(
            source_key=self.source_key,
            url=first_url,
            content=pages[0] if pages else "",
            content_type="text/html",
            metadata={"listing_pages": pages},
        )

    def parse_html(self, html: str, page_url: str) -> list[OpportunityCandidate]:
        return self.parse_pages([html], page_url)

    def parse_pages(self, pages: list[str], page_url: str) -> list[OpportunityCandidate]:
        """Offline, testable parse of the Drupal financing teasers."""
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, tuple[datetime | None, datetime | None]] = {}
        seen: set[str] = set()
        for html in pages:
            tree = HTMLParser(html)
            for card in tree.css("div.node--type-financing"):
                title_node = card.css_first("h2.financing-teaser__title")
                anchor = card_link(card)
                if title_node is None or anchor is None:
                    continue
                href = (anchor.attributes.get("href") or "").strip()
                if not href:
                    continue
                official_url = urljoin(page_url, href)
                if not is_detail_url(official_url) or official_url in seen:
                    continue
                title = clean_text(title_node.text())
                if len(title) < 4:
                    continue
                if card_status(card) == "closed":
                    continue
                seen.add(official_url)
                open_date, close_date = card_dates(card)
                summary = clean_text(card.text())
                authoritative[official_url] = (open_date, close_date)
                candidates.append(
                    OpportunityCandidate(
                        title=title[:180],
                        entity=ENTITY,
                        country=COUNTRY,
                        official_url=official_url,
                        summary=summary[:700] or title,
                        categories=list(CATEGORIES),
                        topics=[SOURCE_KEY],
                        raw_text=summary[:2500] or title,
                        confidence_score=0.76,
                        open_date=open_date,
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
            # its own labelled row: a card without "Clôture" stays None (+ mark).
            open_date, close_date = authoritative.get(candidate.official_url, (None, None))
            candidate.open_date = open_date
            candidate.close_date = close_date
            restored.append(mark_close_unknown(candidate) if close_date is None else candidate)
        return restored

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        pages = raw.metadata.get("listing_pages") if raw.metadata else None
        if isinstance(pages, list) and pages:
            return self.parse_pages([page for page in pages if isinstance(page, str)], raw.url)
        return self.parse_html(raw.content, raw.url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not an FNRS call sheet")
        return ValidationResult(ok=True)
