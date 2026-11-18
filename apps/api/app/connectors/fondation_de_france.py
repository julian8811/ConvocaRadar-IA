"""Fondation de France — appels à projets (France).

Fuente: ``https://www.fondationdefrance.org/fr/appels-a-projets``. Joomla +
YOOtheme: el listado sirve, por cada appel, un ``h3 > a`` hacia
``/fr/appels-a-projets/<slug>`` y un bloque de pares etiquetados con un icono
de calendario:

    Date d'ouverture : 16 novembre 2026
    Date de dépôt des dossiers : 16 décembre 2026

Transporte (verificado en vivo, 2026-11-18): 200 ``text/html``, 208,5 KB, 14
appels (12 con línea de depósito: uno publica dos rondas). Es HTML servido, pero
el plugin JCH Optimize
envuelve **todo** el documento en
``<template class="jchoptimize-reduce-dom__template">`` y lo inyecta en el DOM
con su JS: un parser estricto descarta el contenido del template (Lexbor deja
0 tarjetas si no se desenvuelve). El conector desenvuelve esos templates antes
de parsear — verificado: 28 anclas → 14 appels únicos.

Acceso y política: ``robots.txt`` legible (200, 459 bytes, ``text/plain``).
Permite el listado y prohíbe ``/*?start=`` (paginación), ``/*?format=feed&type=rss``
y ``/*?format=feed&type=atom``. Por eso el conector lee **sólo la primera
página** (la que sirve ``/fr/appels-a-projets``) y nunca pagina ni usa el feed.

Fechas: sólo los pares etiquetados deciden. ``Date d'ouverture`` alimenta
``open_date`` y ``Date de dépôt des dossiers`` el ``close_date``; cuando el appel
publica dos rondas de depósito (dos líneas con la misma etiqueta) el cierre es la
**última** (la ventana sigue abierta hasta ahí) y ambas quedan documentadas en el
resumen. Sin línea de depósito: ``close_date=None`` + marca
``close-date-unknown`` — la fecha de apertura nunca se promueve a cierre. La
fecha autoritativa se restaura **después** de ``thin_fill_candidates``.

El listado no publica estado por tarjeta (el filtro "En cours / À venir / Clos"
es JS), así que los appels ya vencidos llegan con su ``close_date`` y los filtra
la compuerta de vigencia del pipeline, no el conector.
"""

from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import urljoin, urlparse

import structlog
from selectolax.lexbor import LexborHTMLParser as HTMLParser, LexborNode as Node

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import (
    clean_text,
    fetch_httpx_text,
    normalize_text,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "fondation-de-france"
BASE_URL = "https://www.fondationdefrance.org/fr/appels-a-projets"
ENTITY = "Fondation de France"
COUNTRY = "France"
ALLOWED_DOMAINS = ("fondationdefrance.org", "www.fondationdefrance.org")
CATEGORIES = ["grants", "france", "philanthropy", "social"]

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown -- el appel no publica "
    "'Date de dépôt des dossiers'; verificar en la convocatoria oficial]"
)

CALL_PATH_RE = re.compile(r"^/fr/appels-a-projets/[a-z0-9-]+$", re.IGNORECASE)

# JCH Optimize "reduce DOM": el documento servido queda dentro de un template.
TEMPLATE_CLASS_MARKER = 'class="jchoptimize-reduce-dom__template"'

OPEN_LABEL = "date d'ouverture"
# Comparado contra `normalize_text` (sin acentos): "Date de dépôt des dossiers".
CLOSE_LABEL = "date de depot des dossiers"

_FRENCH_MONTHS = {
    "janvier": 1,
    "fevrier": 2,
    "février": 2,
    "mars": 3,
    "avril": 4,
    "mai": 5,
    "juin": 6,
    "juillet": 7,
    "aout": 8,
    "août": 8,
    "septembre": 9,
    "octobre": 10,
    "novembre": 11,
    "decembre": 12,
    "décembre": 12,
}
_FRENCH_DATE_RE = re.compile(r"(\d{1,2})\s+([A-Za-zÀ-ÿ]{3,12})\.?\s+(\d{4})")
_LABEL_SPLIT_RE = re.compile(r"\s*:\s*")


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit unknown-close mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


def is_call_url(url: str) -> bool:
    """True when *url* is a Fondation de France appel à projets page."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return bool(CALL_PATH_RE.match(parsed.path))


def unwrap_templates(html: str) -> str:
    """Replace the JCH reduce-DOM template wrapper with a plain ``div``.

    The plugin stores the whole document inside a ``<template>`` and injects it
    with JS; ``<template>`` content is not part of the parsed tree, so the
    listing would parse as empty. Only the marked wrapper (and its matching
    closing tag) is rewritten — every other tag stays byte-identical.
    """
    text = html or ""
    if TEMPLATE_CLASS_MARKER not in text:
        return text
    text = text.replace(f'<template class="jchoptimize-reduce-dom__template">', "<div>")
    return text.replace("</template>", "</div>")


def parse_french_date(value: str | None) -> datetime | None:
    """Parse ``16 novembre 2026`` into a datetime (locale-independent)."""
    match = _FRENCH_DATE_RE.search(clean_text(value))
    if match is None:
        return None
    month = _FRENCH_MONTHS.get(match.group(2).lower())
    if month is None:
        return None
    try:
        return datetime(int(match.group(3)), month, int(match.group(1)))
    except ValueError:
        return None


def labelled_dates(block_text: str) -> tuple[datetime | None, list[datetime]]:
    """Return (open date, deposit dates) read from a card's labelled pairs."""
    open_date: datetime | None = None
    deposit_dates: list[datetime] = []
    for raw_line in clean_text(block_text).replace(" :", ":").split("|"):
        parts = _LABEL_SPLIT_RE.split(raw_line.strip(), maxsplit=1)
        if len(parts) != 2:
            continue
        label = normalize_text(parts[0])
        value = parts[1]
        if label.endswith(OPEN_LABEL) or label == OPEN_LABEL:
            parsed = parse_french_date(value)
            if parsed is not None and open_date is None:
                open_date = parsed
        elif label.endswith(CLOSE_LABEL) or label == CLOSE_LABEL:
            parsed = parse_french_date(value)
            if parsed is not None:
                deposit_dates.append(parsed)
    return open_date, deposit_dates


def _card_rows(html: str) -> list[tuple[str, str, Node]]:
    """Return (title, url, row node) for each unique appel of the listing."""
    tree = HTMLParser(html or "")
    rows: list[tuple[str, str, Node]] = []
    seen: set[str] = set()
    for anchor in tree.css('a[href*="/appels-a-projets/"]'):
        href = (anchor.attributes.get("href") or "").strip()
        if not href:
            continue
        absolute = urljoin(BASE_URL, href)
        if not is_call_url(absolute) or absolute in seen:
            continue
        title = clean_text(anchor.text())
        if len(title) < 8:
            continue
        row = anchor.parent
        # Sube hasta el bloque que contiene los pares etiquetados con fecha.
        for _ in range(6):
            if row is None:
                break
            text = normalize_text(row.text())
            if OPEN_LABEL in text or CLOSE_LABEL in text:
                break
            row = row.parent
        if row is None:
            continue
        seen.add(absolute)
        rows.append((title, absolute, row))
    return rows


def _card_text(row: Node) -> str:
    """Serialize the labelled lines of a card row as ``label: value | …``."""
    lines: list[str] = []
    for node in row.css("div.uk-panel, div"):
        text = clean_text(node.text())
        lowered = normalize_text(text)
        if OPEN_LABEL in lowered or CLOSE_LABEL in lowered:
            bullet = text.replace(" :", ":")
            if bullet not in lines:
                lines.append(bullet)
    if not lines:
        # Sin nodos por línea: el texto del bloque completo, separado por el
        # icono de calendario que precede a cada par.
        lines = [clean_text(row.text())]
    return " | ".join(lines)


@register(SOURCE_KEY)
class FondationDeFranceConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        try:
            final_url, html, content_type = await fetch_httpx_text(
                self.base_url,
                fallback_content_type="text/html",
                timeout_seconds=45,
                retries=1,
                playwright_fallback=False,
            )
        except Exception as exc:
            logger.warning("fondation_de_france_fetch_failed", url=self.base_url, error=str(exc))
            return RawSourceResult(
                source_key=self.source_key,
                url=self.base_url,
                content="",
                content_type="text/html",
                metadata={"fetch_error": str(exc)},
            )
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=html,
            content_type=content_type,
        )

    def parse_html(self, html: str, page_url: str) -> list[OpportunityCandidate]:
        """Offline, testable parse of the annuaire's first page."""
        unwrapped = unwrap_templates(html)
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, tuple[datetime | None, datetime | None]] = {}
        for title, official_url, row in _card_rows(unwrapped):
            open_date, deposit_dates = labelled_dates(_card_text(row))
            close_date = max(deposit_dates) if deposit_dates else None
            authoritative[official_url] = (open_date, close_date)
            summary_parts = [title]
            if open_date is not None:
                summary_parts.append(f"Ouverture : {open_date:%d/%m/%Y}")
            if deposit_dates:
                summary_parts.append(
                    "Dépôt des dossiers : "
                    + " / ".join(f"{item:%d/%m/%Y}" for item in sorted(deposit_dates))
                )
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=ENTITY,
                    country=COUNTRY,
                    official_url=official_url,
                    language="fr",
                    summary=" — ".join(summary_parts)[:700],
                    categories=list(CATEGORIES),
                    topics=[SOURCE_KEY],
                    raw_text=clean_text(row.text())[:2500] or title,
                    confidence_score=0.78,
                    open_date=open_date,
                    close_date=close_date,
                    external_id=urlparse(official_url).path.rsplit("/", 1)[-1],
                )
            )
        filled = thin_fill_candidates(candidates)
        restored: list[OpportunityCandidate] = []
        for candidate in filled:
            # `thin_fill` reads the card text, where the opening date sits next
            # to the deposit date. Only the labelled pairs decide.
            open_date, close_date = authoritative.get(candidate.official_url, (None, None))
            candidate.open_date = open_date
            candidate.close_date = close_date
            restored.append(mark_close_unknown(candidate) if close_date is None else candidate)
        if not restored:
            logger.warning("fondation_de_france_no_candidates", url=page_url)
        return restored

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_html(raw.content, raw.url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_call_url(candidate.official_url):
            return ValidationResult(
                ok=False, reason="URL is not a Fondation de France appel à projets page"
            )
        return ValidationResult(ok=True)
