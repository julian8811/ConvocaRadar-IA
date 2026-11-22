from __future__ import annotations
import re
from datetime import datetime
from urllib.parse import urljoin, urlparse

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import (
    BROWSER_UA,
    clean_text,
    fetch_httpx_text,
    parse_date_text,
    thin_fill_candidates,
)
from app.connectors.registry import register


ANII_CATEGORY_URLS = (
    "https://anii.org.uy/apoyos/investigacion/",
    "https://anii.org.uy/apoyos/innovacion/",
    "https://anii.org.uy/apoyos/formacion/",
    "https://anii.org.uy/apoyos/emprendimientos/",
)
ANII_CONVOCATORIA_PATTERN = re.compile(r"/apoyos/[^/]+/\d+/[^/?#]+")
# The listing states the convocatoria window in the card's own schedule field
# (`<span class="title-custom">TITULO</span><ul><li>27.10.2026 - 16.12.2026</li></ul>`).
# DD.MM.YYYY is not in the shared date shapes, and the range must not be read as
# prose: only this field is parsed and only its last date is the deadline.
ANII_CARD_DATE_PATTERN = re.compile(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4})\b")
# A table row's date cell holds just the window; anything longer is prose.
ANII_DATE_FIELD_MAX_CHARS = 40
# The card anchor wraps title + schedule; a title that is only a window (the
# table row's date-cell anchor) is not a call and must never become one.
ANII_DATE_RANGE_ONLY = re.compile(
    r"^\s*\d{1,2}\.\d{1,2}\.\d{4}\s*[-–]\s*\d{1,2}\.\d{1,2}\.\d{4}\s*$"
)
ANII_DATE_RANGE_SUFFIX = re.compile(
    r"\s*\d{1,2}\.\d{1,2}\.\d{4}\s*[-–]\s*\d{1,2}\.\d{1,2}\.\d{4}\s*$"
)
CLOSED_KEYWORDS = (
    "informe de cierre",
    "informe-cierre",
    "resolución",
    "resolucion",
    "cerrad",
    "finaliz",
    "conclu",
)


def _date_field_text(container) -> str | None:
    """Text of the card's own schedule field (box card or table row).

    ANII serves the same list twice: as box cards
    (``<li class="open"><a><span class="title-custom">TITULO</span>
    <ul><li>27.10.2026 - 16.12.2026</li></ul></a></li>``) and as table rows that
    put the title and the window in separate ``<td>``, each with its own anchor.
    Both shapes declare the window in a dedicated field, so both are read; the
    row branch only accepts a cell whose whole text is a date/range, never a
    description that happens to mention a date.
    """
    schedule = container.css_first("ul li")
    if schedule is not None:
        return clean_text(schedule.text()) or ""
    row = container.parent
    if row is None or row.tag != "tr":
        return None
    for cell in row.css("td"):
        text = clean_text(cell.text()) or ""
        if len(text) <= ANII_DATE_FIELD_MAX_CHARS and ANII_CARD_DATE_PATTERN.search(text):
            return text
    return None


def _card_close_date(container) -> datetime | None:
    """Close date declared by the card's schedule field, or ``None``.

    ANII renders the window of each call as a dedicated field and labels the
    same two values ``APERTURA`` / ``CIERRE`` on the detail page (verified on
    ``/apoyos/investigacion/701/fondo-vaz-ferreira``), so the last date of the
    field is the deadline. A card without that field (a permanent instrument)
    yields ``None`` instead of borrowing a date from its text.
    """
    field_text = _date_field_text(container)
    if not field_text:
        return None
    matches = ANII_CARD_DATE_PATTERN.findall(field_text)
    if not matches:
        return None
    day, month, year = matches[-1]
    return parse_date_text(f"{day}.{month}.{year}")


def _close_date_for_card(container, context: str) -> datetime | None:
    """Deadline of one card: its schedule field first, card text as fallback."""
    declared = _card_close_date(container) if container is not None else None
    return declared or parse_date_text(context)


NOISE_TITLES = {
    "índice",
    "indice",
    "investigación",
    "investigacion",
    "innovación",
    "innovacion",
    "formación",
    "formacion",
    "emprendimientos",
    "cooperación",
    "cooperacion",
    "documentos útiles",
    "documentos utiles",
    "ver calendario",
    "ver todas",
}


@register("anii-uruguay")
class AniiUruguayConnector:
    source_key = "anii-uruguay"

    def __init__(self, base_url: str | None = None) -> None:
        self.base_url = base_url or ANII_CATEGORY_URLS[0]

    async def fetch(self) -> RawSourceResult:
        pages: list[dict[str, str]] = []
        final_url = self.base_url
        for category_url in ANII_CATEGORY_URLS:
            for page_num in range(3):
                page_url = f"{category_url}?page={page_num}" if page_num > 0 else category_url
                try:
                    page_url_resolved, content, _ = await fetch_httpx_text(
                        page_url,
                        headers={"User-Agent": BROWSER_UA},
                        fallback_content_type="text/html",
                        playwright_fallback=True,
                    )
                    if page_num == 0:
                        final_url = page_url_resolved
                    pages.append({"url": page_url_resolved, "content": content})
                except Exception:
                    break
        combined = "\n".join(f"<!-- page:{page['url']} -->\n{page['content']}" for page in pages)
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=combined,
            content_type="text/html",
            metadata={"pages_fetched": len(pages)},
        )

    def _normalize_url(self, href: str, base_url: str) -> str:
        official_url = urljoin(base_url, href)
        parsed = urlparse(official_url)
        host = parsed.hostname or ""
        if host.endswith("anii.org.uy"):
            official_url = official_url.replace("://www.anii.org.uy", "://anii.org.uy")
        return official_url.split("#")[0].split("?")[0]

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        candidates: list[OpportunityCandidate] = []
        seen: set[str] = set()
        for chunk in raw.content.split("<!-- page:"):
            if "-->" not in chunk:
                continue
            page_url, html = chunk.split("-->", 1)
            page_url = page_url.strip()
            tree = HTMLParser(html)
            for anchor in tree.css("a[href]"):
                href = anchor.attributes.get("href") or ""
                title_node = anchor.css_first("span.title-custom")
                if title_node is not None:
                    title = clean_text(title_node.text())
                else:
                    strong = anchor.css_first("strong")
                    title = clean_text(strong.text() if strong is not None else anchor.text())
                title = ANII_DATE_RANGE_SUFFIX.sub("", title).strip()
                if not href or not title or len(title) < 10:
                    continue
                if ANII_DATE_RANGE_ONLY.match(title):
                    # Table layouts anchor the date cell too: that anchor's text
                    # is the window, not a call.
                    continue
                path = urlparse(urljoin(page_url, href)).path
                if not ANII_CONVOCATORIA_PATTERN.search(path):
                    continue
                lowered_title = title.lower()
                if lowered_title in NOISE_TITLES:
                    continue
                if any(
                    keyword in lowered_title
                    for keyword in ("informe", "resolución", "resolucion", "pdf")
                ):
                    continue
                official_url = self._normalize_url(href, page_url)
                if official_url in seen:
                    continue
                seen.add(official_url)
                context = title
                container = anchor.parent
                if container is not None:
                    context = clean_text(container.text()) or title
                close_date = _close_date_for_card(container, context)
                candidates.append(
                    OpportunityCandidate(
                        title=title[:180],
                        entity="ANII Uruguay",
                        country="Uruguay",
                        official_url=official_url,
                        summary=context[:700] or title[:700],
                        categories=["convocatorias", "investigacion", "innovacion"],
                        topics=["ANII", "Uruguay"],
                        raw_text=context[:2500] or title[:2500],
                        confidence_score=0.76,
                        close_date=close_date,
                        language="es",
                    )
                )
        return thin_fill_candidates(candidates[:200])

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        host = urlparse(candidate.official_url).hostname or ""
        return ValidationResult(ok=bool(candidate.title and host.endswith("anii.org.uy")))
