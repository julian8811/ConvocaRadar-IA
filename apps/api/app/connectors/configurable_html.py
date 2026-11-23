"""Declarative HTML connector — scraper behaviour driven by JSON config.

Instead of hardcoding CSS selectors and extraction logic in Python
classes, ``ConfigurableHtmlConnector`` reads its behaviour from a
``HtmlConnectorConfig`` dataclass (serialised as ``Source.connector_config``).

This allows fixing a source by changing data, not code.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.connectors import common
from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult

logger = logging.getLogger(__name__)


def _container_text(container: Any) -> str:
    """Visible text with newlines preserved so labelled sections still parse."""
    try:
        return (container.text(separator="\n") or "").strip()
    except TypeError:
        return (container.text() or "").strip()


CLOSED_KEYWORDS = (
    "closed",
    "cerrado",
    "application closed",
    "call closed",
    "closed call",
    "cierre cerrado",
)
# Use extraction_detail_limit (25) via get_settings; constant kept for tests that import it
DEEP_FETCH_LIMIT = 25
DETAIL_PAGE_TIMEOUT = 15
PAGINATION_MAX_PAGES = 10

_WEAK_TITLES = frozenset(
    {
        "learn more",
        "leer más",
        "leer mas",
        "ver más",
        "ver mas",
        "más",
        "mas",
        "more",
        "explore",
        "aquí",
        "aqui",
        "here",
        "click here",
        "read more",
        "conoce más",
        "conoce mas",
        "más información",
        "mas informacion",
        "más información aquí",
        "términos de referencia",
        "terminos de referencia",
        "ver noticia",
        "ver convocatoria",
        "ver convocatoria completa",
        "consulta del proceso",
        "ver todas",
        "continúa leyendo",
        "continua leyendo",
        "ver detalles",
        "see more",
        "details",
    }
)


def _is_weak_title(title: str | None) -> bool:
    if not title:
        return True
    normalized = " ".join(title.lower().split())
    return normalized in _WEAK_TITLES or len(normalized) < 4


def _title_from_url(link: str) -> str | None:
    from urllib.parse import unquote, urlparse

    slug = urlparse(link).path.rstrip("/").rsplit("/", 1)[-1]
    if not slug or slug in {"en", "es", "de", "fr", "index.html", "index"}:
        return None
    if "?" in slug:
        slug = slug.split("?", 1)[0]
    slug = unquote(slug)
    for ext in (".pdf", ".docx", ".doc", ".xlsx", ".pptx", ".html", ".htm"):
        if slug.lower().endswith(ext):
            slug = slug[: -len(ext)]
            break
    cleaned = slug.replace("-", " ").replace("_", " ").strip()
    if len(cleaned) < 4:
        return None
    return cleaned.title()


def _recover_weak_title(title: str | None, container: Any, link: str) -> str | None:
    """Replace CTA-only titles with parent text or URL slug."""
    if not _is_weak_title(title):
        return title
    full = common.clean_text(_container_text(container))
    if full:
        lowered = full.lower()
        for weak in sorted(_WEAK_TITLES, key=len, reverse=True):
            if lowered.endswith(weak):
                full = full[: -len(weak)].strip(" -:|")
                lowered = full.lower()
                break
        # Prefer first sentence / clause when the card dumps body copy.
        for sep in (". ", "!", "?"):
            if sep in full and len(full.split(sep, 1)[0]) >= 8:
                full = full.split(sep, 1)[0].strip()
                break
        if full and not _is_weak_title(full) and len(full) >= 8:
            return full[:180]
    return _title_from_url(link) or title


def _detail_limit() -> int:
    try:
        from app.core.config import get_settings as _gs

        return int(_gs().extraction_detail_limit)
    except Exception:
        return DEEP_FETCH_LIMIT


# ── Labelled close date inside the card ─────────────────────────────────────
#
# The list selector often matches the title link of a card, while the deadline
# is a sibling field (`<span>Cierre: <em>23 Oct 2026</em></span>`, the FAPERJ
# cronograma `<p>`). When the source declares ``date_labels``, walking up to the
# enclosing card and reading the labelled date recovers it without inventing one.
# Bounds: a handful of ancestors, a card-sized text, and exactly one label hit
# so the walk can never borrow a sibling card's date.
CARD_DATE_MAX_LEVELS = 4
CARD_DATE_MAX_CHARS = 6000
# A call card carries one deadline field, sometimes plus one opening field
# (`Lançamento do edital` / `Submissão de propostas`). Three or more hits mean
# the walk reached a list of cards, where the nearest date would belong to a
# sibling call.
CARD_DATE_MAX_LABEL_HITS = 2
CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"


# ── Config dataclass ─────────────────────────────────────────────────────────


@dataclass
class HtmlConnectorConfig:
    """Declarative configuration for a configurable HTML connector.

    Each selector field is a **list of CSS selectors** tried in order
    (fallback chain). The first selector that matches wins.
    """

    list_selectors: list[str]
    """CSS selectors for list items (tried in order)."""

    title_selectors: list[str]
    """CSS selectors for title *inside* a matched list item."""

    link_selectors: list[str]
    """CSS selectors for link *inside* a matched list item."""

    content_selectors: list[str]
    """CSS selectors for detail content **or** page-level content block."""

    date_labels: list[str]
    """Text labels that precede close dates (e.g. ``["Cierre:", "Deadline:"]``)."""

    date_within_container: bool = False
    """Read the close date only from the matched item, never from ancestors.

    The generic fallback walks up to the enclosing card so a date rendered next
    to (not inside) the listing container is still found. On table listings that
    makes an undated row borrow a sibling row's date. Sources whose date lives
    inside the row (sdde) set this to True."""

    pagination: dict | None = None
    """Optional pagination config.

    Supported types:
    - ``{"type": "next_link", "selector": "a.next"}`` — follows a "next" link.
    """

    detail_enrichment: bool = False
    """If True, fetch detail pages for low-confidence candidates."""

    reject_news: bool = False
    """If True, reject candidates that look like news posts, not calls.

    Uses :func:`looks_like_news` (news-section URL + no call signal).
    Opt-in per source: listing pages that mix news with calls
    (e.g. gov portals) set it; default off so no source changes
    behaviour unless it asked for it."""

    embedded_json: bool = True
    """If False, skip embedded JSON/JSON-LD extraction for this source.

    Some listings (e.g. secihti.mx) publish a BreadcrumbList/WebSite JSON-LD
    whose ``name``+``url`` pairs are not opportunities; extracting them adds
    the page title and the site root as junk candidates. Default True keeps
    the historical behaviour for every other source."""

    user_agent: str | None = None
    """Optional User-Agent override for this source.
    
    When set, replaces the default ``scraping_user_agent`` for this
    connector's HTTP requests. Useful for sites that block bot User-Agents
    (e.g. CloudFront WAF)."""

    browser_fallback: bool = False
    """If True, re-fetch with Playwright when httpx returns a tiny HTML shell."""

    force_render: bool = False
    """If True, always re-fetch with Playwright (no size gate).

    Explicit opt-in for heavy SSR pages whose content only materialises
    after JS runs (e.g. DynamicWeb dynamic-list modules). Default off so
    no source pays the browser cost unless it asked for it."""

    wait_selector: str | None = None
    """Optional CSS selector Playwright waits for before snapshotting.

    Only used when ``force_render`` is True. Best-effort: a selector that
    never matches falls through after the render timeout, keeping the
    httpx content path intact."""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "HtmlConnectorConfig":
        """Parse and validate a config *dict* (e.g. from JSON API payload).

        Raises ``ValueError`` if required fields are missing or empty.
        """
        errors: list[str] = []

        for field_name in (
            "list_selectors",
            "title_selectors",
            "link_selectors",
            "content_selectors",
            "date_labels",
        ):
            if field_name not in data:
                errors.append(f"Missing required field: {field_name!r}")

        if errors:
            msg = "; ".join(errors)
            raise ValueError(f"Invalid HtmlConnectorConfig: {msg}")

        raw = dict(data)

        # Validate each selector list is a non-empty list of strings
        for field_name in (
            "list_selectors",
            "title_selectors",
            "link_selectors",
            "content_selectors",
            "date_labels",
        ):
            val = raw[field_name]
            if not isinstance(val, list):
                raise ValueError(f"Field {field_name!r} must be a list, got {type(val).__name__}")
            if not val:
                raise ValueError(f"Field {field_name!r} must have at least one entry")

        pagination = raw.get("pagination")
        if pagination is not None and not isinstance(pagination, dict):
            raise ValueError(
                f"Field 'pagination' must be a dict or None, got {type(pagination).__name__}"
            )

        wait_selector = raw.get("wait_selector")
        if wait_selector is not None and not isinstance(wait_selector, str):
            raise ValueError(
                f"Field 'wait_selector' must be a str or None, got {type(wait_selector).__name__}"
            )

        return cls(
            list_selectors=list(raw["list_selectors"]),
            title_selectors=list(raw["title_selectors"]),
            link_selectors=list(raw["link_selectors"]),
            content_selectors=list(raw["content_selectors"]),
            date_labels=list(raw["date_labels"]),
            date_within_container=bool(raw.get("date_within_container", False)),
            pagination=pagination,
            detail_enrichment=bool(raw.get("detail_enrichment", False)),
            reject_news=bool(raw.get("reject_news", False)),
            embedded_json=bool(raw.get("embedded_json", True)),
            user_agent=raw.get("user_agent"),
            browser_fallback=bool(raw.get("browser_fallback", False)),
            force_render=bool(raw.get("force_render", False)),
            wait_selector=wait_selector,
        )

    @classmethod
    def from_json(cls, json_str: str) -> "HtmlConnectorConfig":
        """Parse config from a JSON string.

        Raises ``ValueError`` if the JSON is invalid.
        """
        try:
            data = json.loads(json_str)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid HtmlConnectorConfig JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError("HtmlConnectorConfig JSON must be a JSON object")
        return cls.from_dict(data)


# ── Connector class ──────────────────────────────────────────────────────────


# An edital's schedule lives several pages in; sweep enough text to reach it.
PDF_DATE_SCAN_CHARS = 40000


_RESULT_DOCUMENT_MARKERS = (
    "resultado preliminar",
    "resultado final",
    "resultado do julgamento",
    "lista das propostas aprovadas",
    "propostas aprovadas",
    "resultado da selecao",
    "resultado da seleção",
)


def _is_result_document(text: str) -> bool:
    """True when a PDF is a result/approval list, not a call."""
    head = text[:600].lower()
    return any(marker in head for marker in _RESULT_DOCUMENT_MARKERS)


def _is_pdf_url(url: str) -> bool:
    """True when the URL points at a PDF document rather than a page."""
    path = url.split("?", 1)[0].split("#", 1)[0].lower()
    return path.endswith(".pdf")


class ConfigurableHtmlConnector:
    """Scraper that reads its behaviour from ``HtmlConnectorConfig``.

    Designed to be interchangeable with ``GenericHtmlConnector`` —
    implements the ``SourceConnector`` protocol (``fetch``, ``parse``,
    ``validate``).
    """

    def __init__(
        self,
        source_key: str,
        base_url: str,
        config: dict | HtmlConnectorConfig,
        *,
        entity_name: str | None = None,
        default_country: str | None = None,
        default_categories: list[str] | None = None,
    ) -> None:
        self.source_key = source_key
        self.base_url = base_url
        self._entity_name = entity_name or source_key
        self._default_country = default_country or "Por validar"
        self._default_categories = default_categories or []

        # Normalise config
        if isinstance(config, HtmlConnectorConfig):
            self.config: HtmlConnectorConfig = config
        elif isinstance(config, dict):
            self.config = HtmlConnectorConfig.from_dict(config)
        else:
            raise TypeError(
                f"config must be a dict or HtmlConnectorConfig, got {type(config).__name__}"
            )

        # Diagnostics: tracks which selectors succeeded / failed per run
        self._selector_diagnostics: dict[str, str | None] = {
            "list_selector": None,
            "title_selector": None,
            "link_selector": None,
            "content_selector": None,
        }

    @property
    def selector_diagnostics(self) -> dict[str, str | None]:
        """Return a copy of the selector diagnostics.

        Keys: ``list_selector``, ``title_selector``, ``link_selector`` —
        values are the CSS selector string that matched, or ``None`` if
        none matched.
        """
        return dict(self._selector_diagnostics)

    # ── SourceConnector protocol ─────────────────────────────────────────

    async def fetch(self) -> RawSourceResult:
        """Fetch the source URL and return raw content."""
        kwargs: dict[str, Any] = {"fallback_content_type": "text/html"}
        if self.config.user_agent:
            kwargs["headers"] = {"User-Agent": self.config.user_agent}
        final_url, content, content_type = await common.fetch_httpx_text(
            self.base_url,
            **kwargs,
        )
        # Explicit opt-in render: ALWAYS re-fetch via Playwright, no size gate.
        # For heavy SSR pages whose calls only materialise after JS runs.
        if self.config.force_render:
            try:
                final_url, rendered, content_type = await common.render_page_html(
                    self.base_url,
                    user_agent=self.config.user_agent,
                    wait_until="domcontentloaded",
                    timeout_ms=45000,
                    wait_selector=self.config.wait_selector,
                    post_wait_ms=800,
                )
                if rendered:
                    content = rendered
            except Exception:
                pass
        # Cookie/bot shells often return tiny HTML with 200; opt-in browser render.
        elif self.config.browser_fallback and len(content or "") < 1500:
            try:
                final_url, rendered, content_type = await common.render_page_html(
                    self.base_url,
                    user_agent=self.config.user_agent,
                    wait_until="domcontentloaded",
                    timeout_ms=45000,
                    post_wait_ms=800,
                )
                if rendered and len(rendered) > len(content or ""):
                    content = rendered
            except Exception:
                pass
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=content,
            content_type=content_type,
        )

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        """Parse raw HTML content into opportunity candidates.

        Extraction order:
        1. Embedded JSON (JSON-LD, ``__NEXT_DATA__``) — highest confidence.
        2. CSS selectors from ``self.config`` (fallback chain).
        3. Detail page enrichment for low-confidence candidates.
        4. Pagination (follow next links when configured).
        """
        # ── Step 1: embedded JSON extraction ──────────────────────────
        tree = HTMLParser(raw.content)
        candidates: list[OpportunityCandidate] = []
        seen_urls: set[str] = set()

        embedded = (
            self._collect_embedded_json(tree, raw.url) if self.config.embedded_json else []
        )
        for item in embedded:
            title = str(item.get("name") or item.get("title") or item.get("headline") or "").strip()
            link = str(
                item.get("url") or item.get("link") or item.get("official_url") or ""
            ).strip()
            if link and not link.startswith(("http://", "https://")):
                link = urljoin(raw.url, link)
            if not title or not link or link in seen_urls:
                continue
            seen_urls.add(link)
            summary = str(item.get("description") or item.get("summary") or title).strip()
            close_date = self._candidate_close_date(item, summary)
            raw_text = summary[:2500]
            # Emit closed/past-deadline rows; soft-pass + reconcile own status.
            candidates.append(
                common.fill_candidate_from_content(
                    OpportunityCandidate(
                        title=title[:180],
                        entity=str(item.get("entity") or self._entity_name),
                        country=str(item.get("country") or self._default_country),
                        official_url=link,
                        summary=summary[:700] or title,
                        categories=[
                            str(v) for v in (item.get("categories") or [])[:4] if isinstance(v, str)
                        ],
                        raw_text=raw_text,
                        confidence_score=0.72,
                        close_date=close_date,
                    ),
                    text=summary,
                    page_url=link,
                )
            )

        # ── Step 2: CSS selector extraction ───────────────────────────
        html_candidates = self._extract_from_css(tree, raw.url, seen_urls)
        candidates.extend(html_candidates)

        # ── Step 3: pagination ────────────────────────────────────────
        if self.config.pagination and self.config.pagination.get("type") == "next_link":
            more = await self._fetch_paginated(tree, raw.url, seen_urls)
            candidates.extend(more)

        # ── Step 4: detail page enrichment ────────────────────────────
        if self.config.detail_enrichment and candidates:
            candidates = await self._deep_fetch_candidates(candidates)

        return candidates[:50]

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        """Validate a candidate — basic required-field and closed check."""
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if self._is_closed(
            candidate.title, candidate.summary, candidate.raw_text, candidate.close_date
        ):
            return ValidationResult(ok=False, reason="Opportunity appears closed")
        if self.config.reject_news and common.looks_like_news(
            candidate.title, candidate.summary, candidate.official_url
        ):
            return ValidationResult(ok=False, reason="News item, not a call")
        return ValidationResult(ok=True)

    # ── Internal helpers ─────────────────────────────────────────────────

    def _collect_embedded_json(self, tree: HTMLParser, base_url: str) -> list[dict]:
        """Collect candidates from embedded JSON (JSON-LD, __NEXT_DATA__, etc.).

        Returns a list of dicts with keys: ``name``, ``url``, ``description``, …
        """
        candidates: list[dict] = []
        seen_titles: set[str] = set()
        script_selectors = [
            "script#__NEXT_DATA__",
            "script[type='application/json']",
            "script[type='application/ld+json']",
            "script",
        ]
        for selector in script_selectors:
            for script in tree.css(selector):
                content = (script.text() or "").strip()
                if not content:
                    continue
                payload = None
                try:
                    payload = json.loads(content)
                except json.JSONDecodeError:
                    continue
                for item in self._iter_items(payload):
                    title = str(
                        item.get("name") or item.get("title") or item.get("headline") or ""
                    ).strip()
                    link = str(
                        item.get("url") or item.get("link") or item.get("official_url") or ""
                    ).strip()
                    if title and link and title not in seen_titles:
                        seen_titles.add(title)
                        candidates.append(item)
        return candidates

    def _iter_items(self, payload: object, _depth: int = 0) -> list[dict]:
        """Recursively extract dict items from a parsed JSON payload."""
        if _depth > 5:
            return []
        if isinstance(payload, list):
            items: list[dict] = []
            for item in payload:
                if isinstance(item, dict):
                    items.append(item)
                else:
                    nested = self._maybe_load_json(item)
                    if nested is not None:
                        items.extend(self._iter_items(nested, _depth + 1))
            return items
        if not isinstance(payload, dict):
            nested = self._maybe_load_json(payload)
            return self._iter_items(nested, _depth + 1) if nested is not None else []
        if any(payload.get(field) for field in ("title", "name", "url", "link", "official_url")):
            return [payload]
        items: list[dict] = []
        for key in (
            "items",
            "results",
            "data",
            "opportunities",
            "records",
            "content",
            "itemListElement",
            "@graph",
            "graph",
            "grants",
        ):
            value = payload.get(key)
            parsed = self._maybe_load_json(value)
            if parsed is not None:
                value = parsed
            if isinstance(value, list):
                items.extend(self._iter_items(value, _depth + 1))
            elif isinstance(value, dict):
                items.extend(self._iter_items(value, _depth + 1))
        if not items:
            for value in payload.values():
                parsed = self._maybe_load_json(value)
                if parsed is not None:
                    value = parsed
                if isinstance(value, list):
                    items.extend(self._iter_items(value, _depth + 1))
                elif isinstance(value, dict):
                    items.extend(self._iter_items(value, _depth + 1))
        return items

    @staticmethod
    def _maybe_load_json(value: object) -> dict | list | None:
        """Try to parse a string value as JSON."""
        if not isinstance(value, str):
            return None
        text = value.strip()
        if not text or text[0] not in "[{":
            return None
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return None

    def _extract_from_css(
        self,
        tree: HTMLParser,
        base_url: str,
        seen_urls: set[str],
    ) -> list[OpportunityCandidate]:
        """Extract candidates using CSS selector chain from config."""
        candidates: list[OpportunityCandidate] = []

        # Try each list selector in order
        matched_list_selector: str | None = None
        matched_items: list[Any] = []
        for selector in self.config.list_selectors:
            items = tree.css(selector)
            if items:
                matched_list_selector = selector
                matched_items = items
                break

        self._selector_diagnostics["list_selector"] = matched_list_selector
        if not matched_items:
            return []

        for container in matched_items:
            candidate = self._extract_candidate(container, base_url, seen_urls)
            if candidate is not None:
                candidates.append(candidate)

        return candidates

    def _extract_candidate(
        self,
        container: Any,
        base_url: str,
        seen_urls: set[str],
    ) -> OpportunityCandidate | None:
        """Extract a single candidate from a matched container element."""
        # ── Title (fallback chain) ────────────────────────────────────
        title: str | None = None
        title_selector_used: str | None = None
        for selector in self.config.title_selectors:
            el = container.css_first(selector)
            if el:
                text = common.clean_text(el.text())
                if text:
                    title = text
                    title_selector_used = selector
                    break
        # List selector may match the <a> itself (no descendant title node).
        if not title and getattr(container, "tag", None) == "a":
            title = common.clean_text(container.text()) or None
            if title:
                title_selector_used = ":self"
        self._selector_diagnostics["title_selector"] = title_selector_used
        if not title:
            return None

        # ── Link (fallback chain) ─────────────────────────────────────
        link: str | None = None
        link_selector_used: str | None = None
        for selector in self.config.link_selectors:
            el = container.css_first(selector)
            if el:
                href = el.attributes.get("href")
                if href:
                    link = urljoin(base_url, href)
                    link_selector_used = selector
                    break
        if not link and getattr(container, "tag", None) == "a":
            href = container.attributes.get("href")
            if href:
                link = urljoin(base_url, href)
                link_selector_used = ":self"
        self._selector_diagnostics["link_selector"] = link_selector_used
        if not link:
            return None

        recovered = _recover_weak_title(title, container, link)
        if recovered:
            title = recovered
            if _is_weak_title(title_selector_used or "") or title_selector_used in {
                None,
                "a",
                ":self",
            }:
                self._selector_diagnostics["title_selector"] = title_selector_used or ":recovered"

        # Deduplicate
        if link in seen_urls:
            return None
        seen_urls.add(link)

        # ── Text content ──────────────────────────────────────────────
        text = common.clean_text(container.text())
        lowered = f"{title} {text}".lower()

        if common.looks_like_noise_text(title) or common.looks_like_noise_text(text):
            return None

        # ── Close date ────────────────────────────────────────────────
        close_date = common.extract_close_date(text)

        # Emit closed/past-deadline rows; soft-pass + reconcile own status.
        card_html = container.html if isinstance(getattr(container, "html", None), str) else None

        if close_date is None and self.config.date_labels and not self.config.date_within_container:
            labelled_card = self._labelled_close_date(container)
            if labelled_card is not None:
                close_date, card_node = labelled_card
                node_html = (
                    card_node.html if isinstance(getattr(card_node, "html", None), str) else None
                )
                if node_html and common.is_safe_candidate_snippet(node_html, link):
                    card_html = node_html

        topics = (
            [CLOSE_DATE_UNKNOWN_TOPIC] if close_date is None and self.config.date_labels else []
        )

        return common.fill_candidate_from_content(
            OpportunityCandidate(
                title=title[:180],
                entity=self._entity_name,
                country=self._default_country,
                official_url=link,
                summary=text[:700] or title,
                raw_text=text[:2500],
                topics=topics,
                confidence_score=0.55,
                close_date=close_date,
                snippet_html=card_html,
            ),
            html=card_html,
            text=_container_text(container) or text,
            page_url=link,
        )

    def _labelled_close_date(self, container: Any) -> tuple[datetime, Any] | None:
        """Read the declared close-date label from the enclosing card.

        Returns ``(date, card_node)`` for the nearest ancestor that carries the
        card's labelled deadline, or ``None``. A container with more label hits
        than a single card can hold means the walk reached a list, so it stops
        instead of borrowing a sibling call's date.
        """
        labels = self.config.date_labels
        node = container
        for _ in range(CARD_DATE_MAX_LEVELS):
            node = getattr(node, "parent", None)
            if node is None:
                return None
            text = common.clean_text(node.text())
            if not text or len(text) > CARD_DATE_MAX_CHARS:
                return None
            hits = common.count_close_label_hits(text, labels)
            if hits > CARD_DATE_MAX_LABEL_HITS:
                return None
            if hits == 0:
                continue
            parsed = common.extract_close_date_from_labels(text, labels)
            if parsed is not None:
                return parsed, node
        return None

    def _candidate_close_date(self, item: dict, text: str | None = None) -> datetime | None:
        """Extract a close date from a dict item (embedded JSON)."""
        DATE_FIELDS = (
            "close_date",
            "closeDate",
            "deadline",
            "deadlineDate",
            "deadline_date",
            "closing_date",
            "closingDate",
            "endDate",
            "dueDate",
            "application_deadline",
        )
        for key in DATE_FIELDS:
            value = item.get(key)
            if isinstance(value, list):
                for entry in value:
                    parsed = common.parse_date_text(str(entry))
                    if parsed:
                        return parsed
            elif isinstance(value, dict):
                for nested_key in ("value", "date", "content"):
                    nested_value = value.get(nested_key)
                    if nested_value:
                        parsed = common.parse_date_text(str(nested_value))
                        if parsed:
                            return parsed
            elif value:
                parsed = common.parse_date_text(str(value))
                if parsed:
                    return parsed
        return common.parse_date_text(text)

    def _is_closed(
        self, title: str, summary: str, raw_text: str, close_date: datetime | None
    ) -> bool:
        """Check if an opportunity appears closed."""
        if close_date and close_date.date() < datetime.now(UTC).date():
            return True
        normalized = f"{title} {summary} {raw_text}".lower()
        return any(keyword in normalized for keyword in CLOSED_KEYWORDS)

    # ── Pagination ────────────────────────────────────────────────────

    async def _fetch_paginated(
        self,
        tree: HTMLParser,
        base_url: str,
        seen_urls: set[str],
    ) -> list[OpportunityCandidate]:
        """Follow ``next_link`` pagination and collect additional candidates."""
        pagination = self.config.pagination
        if not pagination:
            return []

        pag_type = pagination.get("type")
        if pag_type != "next_link":
            logger.warning("Unsupported pagination type: %s", pag_type)
            return []

        selector = pagination.get("selector", "a.next")
        all_candidates: list[OpportunityCandidate] = []
        visited: set[str] = {base_url}
        current_url: str | None = base_url

        for _ in range(PAGINATION_MAX_PAGES):
            next_link = self._find_next_link(tree, selector)
            if not next_link:
                break

            next_url = urljoin(base_url, next_link)
            if next_url in visited:
                break
            visited.add(next_url)

            current_url = next_url
            try:
                final_url, content, _content_type = await common.fetch_httpx_text(
                    next_url,
                    fallback_content_type="text/html",
                )
            except Exception:
                logger.exception("Failed to fetch pagination page: %s", next_url)
                break

            page_tree = HTMLParser(content)
            candidates = self._extract_from_css(page_tree, final_url, seen_urls)
            all_candidates.extend(candidates)

            tree = page_tree  # Continue from the new page

        return all_candidates

    @staticmethod
    def _find_next_link(tree: HTMLParser, selector: str) -> str | None:
        """Find the 'next page' link in the parsed HTML tree."""
        el = tree.css_first(selector)
        if el:
            href = el.attributes.get("href")
            if href:
                return href.strip()
        return None

    # ── Detail page enrichment ────────────────────────────────────────

    async def _deep_fetch_candidates(
        self,
        candidates: list[OpportunityCandidate],
    ) -> list[OpportunityCandidate]:
        """Enrich candidates with confidence<0.82 OR missing funding via detail pages.

        Bounded by Semaphore(25) per spec Requirement: Detail Gate Correction + Concurrency Bound.
        """
        import asyncio

        to_enrich = [
            c for c in candidates if c.confidence_score < 0.82 or not c.funding_amount_raw
        ][: _detail_limit()]
        if not to_enrich:
            return candidates

        sem = asyncio.Semaphore(25)

        async def _bounded(url: str):
            async with sem:
                return await self._enrich_from_detail(url)

        tasks = {c.official_url: _bounded(c.official_url) for c in to_enrich}
        results = await asyncio.gather(*tasks.values(), return_exceptions=True)

        url_to_data: dict[str, dict | None] = {}
        for url, task in zip(tasks, results):
            url_to_data[url] = task if isinstance(task, dict) else None

        enriched: list[OpportunityCandidate] = []
        for c in candidates:
            detail = url_to_data.get(c.official_url)
            if detail:
                from dataclasses import replace as _replace

                merged = common.apply_extracted_fields(c, detail, prefer_extracted_text=True)
                if detail.get("categories") and not c.categories:
                    merged = _replace(
                        merged, categories=detail["categories"] or self._default_categories
                    )
                enriched.append(_replace(merged, confidence_score=0.82))
            else:
                enriched.append(c)
        return enriched

    async def _enrich_from_detail(self, url: str) -> dict | None:
        """Fetch a detail page and extract every opportunity field we can read.

        A PDF target is read as text: publishers such as FAPERJ keep the
        closing date only inside the edital, so treating the URL as HTML would
        leave the candidate undated and the vigencia gate would quarantine it.
        """
        if _is_pdf_url(url):
            return await self._enrich_from_pdf(url)
        try:
            _, content, _content_type = await common.fetch_httpx_text(
                url,
                timeout_seconds=DETAIL_PAGE_TIMEOUT,
                retries=1,
            )
        except Exception:
            return None

        result = common.extract_page_fields(html=content, page_url=url)
        return result if result.get("title") else None

    async def _enrich_from_pdf(self, url: str) -> dict | None:
        """Extract fields from a PDF edital (dates live in the document)."""
        try:
            # fetch_httpx_bytes usa scraping_timeout_seconds del settings;
            # no acepta un timeout propio.
            _, raw, _content_type = await common.fetch_httpx_bytes(url, retries=1)
        except Exception:
            return None
        text = common.pdf_bytes_to_text(raw)
        if not text.strip():
            return None
        if _is_result_document(text):
            return None
        # El cronograma de un edital cae varias paginas adentro: se barre mas
        # texto que en una pagina HTML (4000 por defecto).
        _open, close = common.extract_dates(text, max_chars=PDF_DATE_SCAN_CHARS)
        result = common.extract_page_fields(text=text, page_url=url)
        if close is not None:
            result["close_date"] = close
        return result if result.get("close_date") else None
