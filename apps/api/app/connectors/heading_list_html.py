from __future__ import annotations

from datetime import UTC, datetime
from urllib.parse import urljoin, urlparse

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import (
    BROWSER_UA,
    clean_text,
    count_close_label_hits,
    extract_close_date_from_labels,
    fetch_httpx_text,
    looks_like_noise_text,
    parse_date_text,
    thin_fill_candidates,
)


CLOSED_KEYWORDS = (
    "terminated",
    "closed",
    "cerrad",
    "finaliz",
    "archiv",
    "upcoming",
)

# Deadline labels live in a field of the call card, not in the heading text:
# ``<div class="field octo-call-deadline"><div>Deadline</div> November 19,
# 2026 - 13:00 CET</div>``. ``Opens`` is the mirror field for the opening date.
CARD_DEADLINE_LABELS = ("Deadline",)
CARD_OPENS_LABELS = ("Opens", "Opening date")
CARD_MAX_LEVELS = 4
CARD_MAX_CHARS = 6000
CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
NOISE_TITLES = {
    "grants & prizes",
    "grants and prizes",
    "apply for grants",
    "open calls",
    "grid",
    "smaller projects",
}
NOISE_KEYWORDS = ("menu", "hovedmenu", "mobil", "footer", "breadcrumb")


class HeadingListHtmlConnector:
    def __init__(
        self,
        source_key: str,
        base_url: str,
        *,
        entity_name: str,
        default_country: str,
        allowed_domains: list[str],
    ) -> None:
        self.source_key = source_key
        self.base_url = base_url
        self.entity_name = entity_name
        self.default_country = default_country
        self.allowed_domains = allowed_domains

    async def fetch(self) -> RawSourceResult:
        final_url, content, content_type = await fetch_httpx_text(
            self.base_url,
            headers={"User-Agent": BROWSER_UA, "Accept": "text/html,application/xhtml+xml"},
            fallback_content_type="text/html",
            playwright_fallback=False,
        )
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=content,
            content_type=content_type,
        )

    def _link_for_heading(self, heading, base_host: str) -> tuple[str, str]:
        anchor = heading.css_first("a[href]")
        if anchor:
            title = clean_text(anchor.text())
            href = anchor.attributes.get("href") or ""
            return title, href
        title = clean_text(heading.text())
        container = heading.parent
        for _ in range(4):
            if container is None:
                break
            anchor = container.css_first("a[href]")
            if anchor:
                href = anchor.attributes.get("href") or ""
                if href and not href.startswith("#"):
                    return title, href
            container = container.parent
        return title, ""

    def _card_for_heading(self, heading):
        """Nearest ancestor that carries the card's single labelled deadline."""
        node = heading
        for _ in range(CARD_MAX_LEVELS):
            node = getattr(node, "parent", None)
            if node is None:
                return None
            text = clean_text(node.text())
            if not text or len(text) > CARD_MAX_CHARS:
                return None
            hits = count_close_label_hits(text, CARD_DEADLINE_LABELS + CARD_OPENS_LABELS)
            if hits > 2:
                return None
            if hits == 0:
                continue
            deadline_hits = count_close_label_hits(text, CARD_DEADLINE_LABELS)
            opens_hits = count_close_label_hits(text, CARD_OPENS_LABELS)
            # One deadline per card; ``Opens`` may accompany it. Two deadlines
            # mean the walk already covers several cards.
            if deadline_hits > 1:
                return None
            if deadline_hits or opens_hits == 1:
                return node
        return None

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        tree = HTMLParser(raw.content)
        candidates: list[OpportunityCandidate] = []
        seen: set[str] = set()
        base_host = urlparse(raw.url).netloc
        for heading in tree.css("h2, h3, h4"):
            title, href = self._link_for_heading(heading, base_host)
            if not title or len(title) < 12:
                continue
            normalized = title.lower()
            if normalized in NOISE_TITLES or looks_like_noise_text(title):
                continue
            if any(keyword in normalized for keyword in NOISE_KEYWORDS):
                continue
            if any(keyword in normalized for keyword in CLOSED_KEYWORDS):
                continue
            if not href:
                continue
            official_url = urljoin(raw.url, href)
            if official_url in seen:
                continue
            seen.add(official_url)
            container = heading.parent
            context = clean_text(container.text()) if container else title

            # The deadline/opening fields are siblings of the title block, so
            # read them from the enclosing card before giving up.
            card = self._card_for_heading(heading)
            card_text = clean_text(card.text()) if card is not None else ""
            close_date = (
                extract_close_date_from_labels(card_text, CARD_DEADLINE_LABELS)
                if card_text
                else None
            )
            open_date = (
                extract_close_date_from_labels(card_text, CARD_OPENS_LABELS) if card_text else None
            )

            if close_date is None:
                close_date = parse_date_text(context)
            if close_date and close_date.date() < datetime.now(UTC).date():
                continue
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=self.entity_name,
                    country=self.default_country,
                    official_url=official_url,
                    summary=context[:700] or title[:700],
                    categories=["grants", "research", "health"],
                    topics=(
                        [self.entity_name]
                        if close_date is not None
                        else [self.entity_name, CLOSE_DATE_UNKNOWN_TOPIC]
                    ),
                    raw_text=context[:2500] or title[:2500],
                    confidence_score=0.72,
                    close_date=close_date,
                    open_date=open_date,
                )
            )
        return thin_fill_candidates(candidates[:40])

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        host = urlparse(candidate.official_url).hostname or ""
        allowed = any(
            host == domain or host.endswith(f".{domain}") for domain in self.allowed_domains
        )
        return ValidationResult(ok=bool(candidate.title and candidate.official_url and allowed))
