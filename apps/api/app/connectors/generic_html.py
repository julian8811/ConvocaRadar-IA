import asyncio
import json
import re
import time
from datetime import UTC, datetime
from urllib.parse import urljoin, urlparse

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.connectors.common import (
    apply_extracted_fields,
    clean_text,
    count_close_label_hits,
    extract_close_date,
    extract_close_date_from_labels,
    extract_page_fields,
    fetch_httpx_text,
    fill_candidate_from_content,
    looks_like_noise_text,
    parse_date_text,
)
from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult

DEEP_FETCH_LIMIT = 25
DETAIL_PAGE_TIMEOUT = 15
RESOLVE_URL_TIMEOUT = 20  # Max seconds to spend resolving base URL

# Bounds for the opt-in card-date walk (see ``card_date_labels``).
CARD_DATE_MAX_LEVELS = 4
CARD_DATE_MAX_CHARS = 6000
CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"


def _detail_limit() -> int:
    try:
        from app.core.config import get_settings as _gs

        return int(_gs().extraction_detail_limit)
    except Exception:
        return DEEP_FETCH_LIMIT


CLOSED_KEYWORDS = (
    "closed",
    "cerrado",
    "cerrada",
    "application closed",
    "call closed",
    "closed call",
    "cierre cerrado",
    "cierre definitivo",
    "finalizado",
    "finalizada",
    "vencido",
    "vencida",
    "expirado",
    "expirada",
    "deadline passed",
    "application deadline passed",
    "no longer accepting",
    "not accepting applications",
    "applications closed",
    "submission closed",
    "encerrado",
    "fechado",
    "fechada",
    "findado",
    "concluído",
    "concluida",
)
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


class GenericHtmlConnector:
    # Common URL path patterns that government/convocatoria portals use
    FALLBACK_PATTERNS = (
        "/convocatorias",
        "/es/convocatorias",
        "/convocatorias-abiertas",
        "/convocatorias-concursos",
        "/convocatorias-y-concursos",
        "/convocatorias/",
        "/oportunidades",
        "/web/guest/convocatorias",
        "/web/entidad/convocatorias",
        "/tramites-y-servicios/convocatorias",
        "/tramites-servicios/convocatorias",
        "/seccion/convocatorias",
        "/node/41",  # Common Drupal pattern
        "/funding-opportunities",
        "/funding",
        "/grants",
        "/grant-opportunities",
        "/open-calls",
        "/calls",
        "/opportunities",
        "/becas",
        "/becas-y-convocatorias",
        "/ayudas-y-subvenciones",
        "/subvenciones",
        "/licitaciones",
        "/contratacion",
        "/programas-de-innovacion",
        "/financiacion",
        "/financiamiento",
        "/editais",  # Portuguese (Brazil/Finep)
        "/chamadas-publicas",
        "/oportunidades-de-investigacion",
        "/investigacion/convocatorias",
    )

    def __init__(
        self,
        source_key: str,
        base_url: str,
        *,
        entity_name: str | None = None,
        default_country: str | None = None,
        default_categories: list[str] | None = None,
        card_date_labels: tuple[str, ...] | None = None,
    ) -> None:
        self.source_key = source_key
        self.base_url = base_url
        self._entity_name = entity_name or source_key
        self._default_country = default_country or "Por validar"
        self._default_categories = default_categories or []
        self._resolved_url: str | None = None
        # Opt-in: read the close date from a labelled field of the enclosing
        # card when the matched container (often the title link) has none.
        # Default empty → no source changes behaviour unless it asks for it.
        self.card_date_labels: tuple[str, ...] = tuple(card_date_labels or ())

    def _labelled_card_close_date(self, container) -> datetime | None:
        """Read the declared close-date label from the enclosing card."""
        if not self.card_date_labels:
            return None
        node = container
        for _ in range(CARD_DATE_MAX_LEVELS):
            node = getattr(node, "parent", None)
            if node is None:
                return None
            card_text = clean_text(node.text())
            if not card_text or len(card_text) > CARD_DATE_MAX_CHARS:
                return None
            hits = count_close_label_hits(card_text, self.card_date_labels)
            if hits > 1:
                return None
            if hits == 0:
                continue
            parsed = extract_close_date_from_labels(card_text, self.card_date_labels)
            if parsed is not None:
                return parsed
        return None

    async def _try_url(
        self, url: str, *, playwright_fallback: bool = False
    ) -> tuple[str, str, str] | None:
        """Try fetching a URL, return (final_url, content, content_type) or None.

        ``playwright_fallback`` defaults to False during URL discovery to avoid
        expensive Playwright launches for every fallback pattern (can exhaust
        the per-source timeout limit of 180s).
        """
        try:
            return await fetch_httpx_text(
                url, fallback_content_type="text/html", playwright_fallback=playwright_fallback
            )
        except Exception:
            return None

    def _parent_paths(self, url: str) -> list[str]:
        """Generate parent paths from most specific to domain root."""
        parsed = urlparse(url)
        domain = f"{parsed.scheme}://{parsed.hostname}"
        paths = parsed.path.rstrip("/").split("/")
        parents: list[str] = []
        for i in range(len(paths), 0, -1):
            parent = domain + "/".join(paths[:i])
            if parent != url.rstrip("/"):
                parents.append(parent)
        parents.append(domain)
        return parents

    async def _resolve_base_url(self) -> str:
        """Try original URL, then parent paths, fallback patterns, then homepage.

        Gives up after RESOLVE_URL_TIMEOUT seconds to avoid blocking the
        entire source run on a broken base URL.
        """
        deadline = time.monotonic() + RESOLVE_URL_TIMEOUT

        # 1. Try original URL first
        result = await self._try_url(self.base_url)
        if result is not None:
            self._resolved_url = result[0]
            return self._resolved_url

        # 2. Try parent paths (e.g. /a/b/c → /a/b, /a, /)
        parsed = urlparse(self.base_url)
        domain = f"{parsed.scheme}://{parsed.hostname}"

        for parent in self._parent_paths(self.base_url):
            if time.monotonic() > deadline:
                break
            if parent == domain:
                continue  # Will try as last resort
            result = await self._try_url(parent)
            if result is not None:
                self._resolved_url = result[0]
                return self._resolved_url

        # 3. Try common fallback patterns on domain root
        for path in self.FALLBACK_PATTERNS:
            if time.monotonic() > deadline:
                break
            test_url = urljoin(domain, path)
            if test_url == self.base_url:
                continue
            result = await self._try_url(test_url)
            if result is not None:
                self._resolved_url = result[0]
                return self._resolved_url

        # 4. Last resort: try domain homepage and let parse() find convocatorias links
        if time.monotonic() <= deadline:
            result = await self._try_url(domain)
            if result is not None:
                self._resolved_url = result[0]
                return self._resolved_url

        return self.base_url

    async def fetch(self) -> RawSourceResult:
        resolved_url = await self._resolve_base_url()
        final_url, content, content_type = await fetch_httpx_text(
            resolved_url, fallback_content_type="text/html"
        )
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=content,
            content_type=content_type,
        )

    def _title_from_container(self, container) -> tuple[str, str]:
        link = None
        for anchor in container.css("a"):
            href = anchor.attributes.get("href") or ""
            text = (anchor.text() or "").strip()
            if href and text:
                link = anchor
                break
        if link:
            return clean_text(link.text()), link.attributes.get("href") or ""
        heading = container.css_first("h1, h2, h3, h4")
        if heading:
            return clean_text(heading.text()), ""
        text = clean_text(container.text())
        return text[:180], ""

    def _maybe_load_json(self, value: object) -> object | None:
        if not isinstance(value, str):
            return None
        text = value.strip()
        if not text or text[0] not in "[{":
            return None
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return None

    def _candidate_close_date(self, item: dict, text: str | None = None) -> datetime | None:
        for key in DATE_FIELDS:
            value = item.get(key)
            if isinstance(value, list):
                for entry in value:
                    parsed = parse_date_text(str(entry))
                    if parsed:
                        return parsed
            elif isinstance(value, dict):
                for nested_key in ("value", "date", "content"):
                    nested_value = value.get(nested_key)
                    if nested_value:
                        parsed = parse_date_text(str(nested_value))
                        if parsed:
                            return parsed
            elif value:
                parsed = parse_date_text(str(value))
                if parsed:
                    return parsed
        return parse_date_text(text)

    def _is_closed(
        self, title: str, summary: str, raw_text: str, close_date: datetime | None
    ) -> bool:
        if close_date and close_date.date() < datetime.now(UTC).date():
            return True
        normalized = f"{title} {summary} {raw_text}".lower()
        return any(keyword in normalized for keyword in CLOSED_KEYWORDS) or looks_like_noise_text(
            normalized
        )

    def _iter_items(self, payload: object, _depth: int = 0) -> list[dict]:
        if _depth > 5:
            return []
        if isinstance(payload, list):
            items: list[dict] = []
            for item in payload:
                if isinstance(item, dict):
                    items.append(item)
                else:
                    parsed = self._maybe_load_json(item)
                    if parsed is not None:
                        items.extend(self._iter_items(parsed, _depth + 1))
            return items
        if not isinstance(payload, dict):
            parsed = self._maybe_load_json(payload)
            return self._iter_items(parsed, _depth + 1) if parsed is not None else []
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

    def _collect_ld_json(self, tree: HTMLParser) -> list[dict]:
        candidates: list[dict] = []
        seen_titles: set[str] = set()
        for script in tree.css("script[type='application/ld+json']"):
            content = (script.text() or "").strip()
            if not content:
                continue
            try:
                payload = json.loads(content)
            except json.JSONDecodeError:
                continue
            for item in self._iter_items(payload):
                title = str(item.get("name") or item.get("title") or "").strip()
                link = str(
                    item.get("url") or item.get("link") or item.get("official_url") or ""
                ).strip()
                if title and link and title not in seen_titles:
                    seen_titles.add(title)
                    candidates.append(item)
        return candidates

    def _collect_embedded_json(self, tree: HTMLParser) -> list[dict]:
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
                    if "self.__next_f.push" in content or "__NEXT_DATA__" in content:
                        fragments = re.findall(r"\{.*\}", content, flags=re.DOTALL)
                        for fragment in fragments[:6]:
                            try:
                                payload = json.loads(fragment)
                                break
                            except json.JSONDecodeError:
                                continue
                if payload is None:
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

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        if raw.content_type.startswith("application/json") or raw.content.lstrip().startswith("{"):
            try:
                payload = json.loads(raw.content)
            except json.JSONDecodeError:
                payload = {}
            items = self._iter_items(payload)
            candidates: list[OpportunityCandidate] = []
            for item in items:
                title = str(item.get("title") or item.get("name") or "").strip()
                link = str(
                    item.get("url") or item.get("link") or item.get("official_url") or ""
                ).strip()
                if not title or not link:
                    continue
                summary = str(item.get("summary") or item.get("description") or title).strip()
                close_date = self._candidate_close_date(item, summary)
                raw_text = summary[:2500]
                # Emit closed/past-deadline rows; soft-pass + reconcile own status.
                candidates.append(
                    OpportunityCandidate(
                        title=title[:180],
                        entity=str(item.get("entity") or self._entity_name),
                        country=str(item.get("country") or self._default_country),
                        official_url=link,
                        summary=summary[:700] or title,
                        categories=[
                            str(value)
                            for value in (item.get("categories") or [])[:4]
                            if isinstance(value, str)
                        ],
                        topics=[
                            str(value)
                            for value in (item.get("topics") or [])[:4]
                            if isinstance(value, str)
                        ],
                        raw_text=raw_text,
                        confidence_score=0.55,
                        close_date=close_date,
                    )
                )
            if candidates:
                candidates = await self._deep_fetch_candidates(candidates)
            return candidates[:50]

        tree = HTMLParser(raw.content)
        ld_json_items = self._collect_ld_json(tree)
        embedded_json_items = self._collect_embedded_json(tree)
        if embedded_json_items:
            ld_json_items.extend(item for item in embedded_json_items if item not in ld_json_items)
        if ld_json_items:
            candidates: list[OpportunityCandidate] = []
            seen: set[str] = set()
            for item in ld_json_items:
                title = str(item.get("title") or item.get("name") or "").strip()
                link = str(
                    item.get("url") or item.get("link") or item.get("official_url") or ""
                ).strip()
                if link and not link.startswith(("http://", "https://")):
                    link = urljoin(raw.url, link)
                if not title or not link or link in seen:
                    continue
                seen.add(link)
                summary = str(item.get("description") or item.get("summary") or title).strip()
                close_date = self._candidate_close_date(item, summary)
                raw_text = summary[:2500]
                # Emit closed/past-deadline rows; soft-pass + reconcile own status.
                candidates.append(
                    OpportunityCandidate(
                        title=title[:180],
                        entity=str(item.get("entity") or self._entity_name),
                        country=str(item.get("country") or self._default_country),
                        official_url=link,
                        summary=summary[:700] or title,
                        categories=[
                            str(value)
                            for value in (item.get("categories") or [])[:4]
                            if isinstance(value, str)
                        ]
                        or ["opportunity"],
                        topics=[
                            str(value)
                            for value in (item.get("topics") or [])[:4]
                            if isinstance(value, str)
                        ],
                        raw_text=raw_text,
                        confidence_score=0.72,
                        close_date=close_date,
                    )
                )
            if candidates:
                candidates = await self._deep_fetch_candidates(candidates)
                return candidates[:50]
        candidates: list[OpportunityCandidate] = []
        candidates_seen: set[str] = set()
        selectors = [
            "article",
            "article a",
            ".card",
            ".card a",
            ".card-body",
            ".card-content",
            ".views-row",
            ".views-row a",
            ".teaser",
            "li",
            "tr",
            "[class*='grant']",
            "[class*='call']",
            "[class*='opportunity']",
            "[class*='convoc']",
            "[class*='concurso']",
            "[class*='beca']",
            "[class*='funding']",
            "[class*='proposal']",
            "[class*='edital']",
            "[class*='chamada']",
            "[class*='item-list']",
            "[class*='node']",
            "[class*='field-content']",
            ".listing",
            ".list",
            ".item",
            ".result-item",
            ".search-result",
            ".post",
            ".entry",
            ".hentry",
            "table tr",
            "tbody tr",
            "[role='listitem']",
        ]
        for selector in selectors:
            for container in tree.css(selector):
                title, href = self._title_from_container(container)
                text = (container.text() or "").strip()
                lowered = f"{title} {text}".lower()
                if not title or not href:
                    continue
                if looks_like_noise_text(title) or looks_like_noise_text(text):
                    continue
                if not any(
                    word in lowered
                    for word in [
                        "convocatoria",
                        "convocatorias",
                        "grant",
                        "grant opportunity",
                        "funding",
                        "funding opportunity",
                        "beca",
                        "becas",
                        "call",
                        "calls",
                        "open call",
                        "call for",
                        "call for proposals",
                        "call for applications",
                        "scholarship",
                        "scholarships",
                        "award",
                        "awards",
                        "program",
                        "programme",
                        "programs",
                        "opportunity",
                        "opportunities",
                        "proposal",
                        "proposals",
                        "request for applications",
                        "request for proposals",
                        "request for quotation",
                        "subvencion",
                        "subvenciones",
                        "ayuda",
                        "ayudas",
                        "financiamiento",
                        "financiacion",
                        "licitacion",
                        "licitaciones",
                        "chamada",
                        "chamadas",
                        "edital",
                        "editais",
                        "bolsa",
                        "bolsas",
                        "concurso",
                        "premio",
                        "premios",
                        "contratacion",
                    ]
                ):
                    continue
                official_url = urljoin(raw.url, href)
                if official_url in candidates_seen:
                    continue
                candidates_seen.add(official_url)
                close_date = extract_close_date(text)
                if close_date is None:
                    close_date = self._labelled_card_close_date(container)
                # Emit closed/past-deadline rows; soft-pass + reconcile own status.
                card_html = (
                    container.html if isinstance(getattr(container, "html", None), str) else None
                )
                candidates.append(
                    OpportunityCandidate(
                        title=title[:180],
                        entity=self._entity_name,
                        country=self._default_country,
                        official_url=official_url,
                        summary=text[:700] or title,
                        raw_text=text[:2500],
                        topics=(
                            [CLOSE_DATE_UNKNOWN_TOPIC]
                            if close_date is None and self.card_date_labels
                            else []
                        ),
                        confidence_score=0.55,
                        close_date=close_date,
                        snippet_html=card_html,
                    )
                )
        if not candidates:
            for link in tree.css("a"):
                text = (link.text() or "").strip()
                href = link.attributes.get("href")
                if not text or not href:
                    continue
                lowered = text.lower()
                if looks_like_noise_text(text):
                    continue
                if any(
                    word in lowered
                    for word in [
                        "convocatoria",
                        "convocatorias",
                        "grant",
                        "grant opportunity",
                        "funding",
                        "funding opportunity",
                        "beca",
                        "becas",
                        "call",
                        "calls",
                        "open call",
                        "call for",
                        "call for proposals",
                        "call for applications",
                        "scholarship",
                        "scholarships",
                        "award",
                        "awards",
                        "program",
                        "programme",
                        "programs",
                        "opportunity",
                        "opportunities",
                        "proposal",
                        "proposals",
                        "request for applications",
                        "request for proposals",
                        "request for quotation",
                        "subvencion",
                        "subvenciones",
                        "ayuda",
                        "ayudas",
                        "financiamiento",
                        "financiacion",
                        "licitacion",
                        "licitaciones",
                        "chamada",
                        "chamadas",
                        "edital",
                        "editais",
                        "bolsa",
                        "bolsas",
                        "concurso",
                        "premio",
                        "premios",
                        "contratacion",
                    ]
                ):
                    official_url = urljoin(raw.url, href)
                    if official_url in candidates_seen:
                        continue
                    candidates_seen.add(official_url)
                    close_date = extract_close_date(text)
                    # Emit closed/past-deadline rows; soft-pass + reconcile own status.
                    candidates.append(
                        OpportunityCandidate(
                            title=text[:180],
                            entity=self._entity_name,
                            country=self._default_country,
                            official_url=official_url,
                            summary=text,
                            raw_text=text,
                            confidence_score=0.45,
                            close_date=close_date,
                        )
                    )
        # Fill list-card fields, then deep-fetch detail pages for the rest.
        if candidates:
            candidates = [
                fill_candidate_from_content(
                    item, text=item.raw_text or item.summary, page_url=item.official_url
                )
                for item in candidates
            ]
            candidates = await self._deep_fetch_candidates(candidates)
        return candidates[:50]

    async def _enrich_from_detail(self, url: str) -> dict | None:
        """Fetch a detail page and extract every opportunity field we can read."""
        try:
            _, content, _content_type = await fetch_httpx_text(
                url,
                timeout_seconds=DETAIL_PAGE_TIMEOUT,
                retries=1,
            )
        except Exception:
            return None

        result = extract_page_fields(html=content, page_url=url)
        return result if result.get("title") else None

    async def _deep_fetch_candidates(
        self,
        candidates: list[OpportunityCandidate],
    ) -> list[OpportunityCandidate]:
        """Enrich candidates with confidence<0.82 OR missing funding via detail pages.

        Bounded by Semaphore(25) — mirrors ConfigurableHtml gate correction.
        """
        from dataclasses import replace as _replace

        candidates = [
            fill_candidate_from_content(
                item, text=item.raw_text or item.summary, page_url=item.official_url
            )
            for item in candidates
        ]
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
                merged = apply_extracted_fields(c, detail, prefer_extracted_text=True)
                enriched.append(_replace(merged, confidence_score=0.82))
            else:
                enriched.append(c)
        return enriched

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if self._is_closed(
            candidate.title, candidate.summary, candidate.raw_text, candidate.close_date
        ):
            return ValidationResult(ok=False, reason="Opportunity appears closed")
        return ValidationResult(ok=True)
