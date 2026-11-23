from __future__ import annotations

import asyncio
import html
import re
import socket
import time
from collections.abc import Callable, Sequence
from datetime import date, datetime
import unicodedata
import ipaddress
from typing import Any, Protocol, cast
from urllib.parse import urljoin, urlparse  # noqa: F401 — kept at module level by test_scraper_fixes guard

import structlog
import httpx

from app.connectors.base import OpportunityCandidate
from app.core.config import get_settings
from app.core.http_client import http_client

logger = structlog.get_logger(__name__)

# ── Fetch engines ─────────────────────────────────────────────────────────
# Some sources answer 403 to *every* plain httpx request and only accept the
# same request when the client presents a browser TLS fingerprint. That is not
# a header problem: Cloudflare/Imperva fingerprint the handshake. ``curl_cffi``
# reproduces a real browser fingerprint, so those sources stop needing the
# single global Playwright slot.
#
# Measured 2026-11-21 from the production host, per source:
#   afdb             httpx 403 -> curl_cffi 200, 18 candidates, all with dates
#   british-academy  httpx 403 -> curl_cffi 200, 6 candidates
#   adb              curl_cffi 200 is a SearchStax widget shell -> 0 rows, so
#                    it stays on the render path (see connectors/adb.py)
#   caf              certificate chain, not fingerprint: unaffected
#
# Profile acceptance is per host and drifts, so a source declares its
# impersonation explicitly instead of trusting a library default.
FETCH_ENGINE_HTTPX = "httpx"
FETCH_ENGINE_CURL_CFFI = "curl_cffi"
FETCH_ENGINES = (FETCH_ENGINE_HTTPX, FETCH_ENGINE_CURL_CFFI)
DEFAULT_CURL_IMPERSONATE = "chrome"


def resolve_fetch_engine(
    connector_config: dict | None = None,
    *,
    default_engine: str = FETCH_ENGINE_HTTPX,
    default_impersonate: str = DEFAULT_CURL_IMPERSONATE,
) -> tuple[str, str]:
    """Resolve ``(engine, impersonate)`` for one source.

    ``connector_config`` keys: ``fetch_engine`` and ``curl_impersonate``. An
    unknown engine value falls back to *default_engine* instead of raising: a
    typo in one seed row must not take a source offline.
    """
    config = connector_config or {}
    fallback = default_engine if default_engine in FETCH_ENGINES else FETCH_ENGINE_HTTPX
    requested = str(config.get("fetch_engine") or "").strip().lower()
    if requested and requested not in FETCH_ENGINES:
        logger.warning(
            "fetch_engine_unknown_value",
            requested=requested,
            fallback=fallback,
            valid=list(FETCH_ENGINES),
        )
    engine = requested or fallback
    if engine not in FETCH_ENGINES:
        engine = fallback
    impersonate = str(config.get("curl_impersonate") or default_impersonate).strip()
    return engine, impersonate or DEFAULT_CURL_IMPERSONATE


def _engine_available(engine: str) -> bool:
    """True when *engine*'s optional dependency is importable."""
    if engine != FETCH_ENGINE_CURL_CFFI:
        return True
    try:
        import curl_cffi  # noqa: F401 — availability probe only
    except Exception:
        return False
    return True


def _normalize_body(
    final_url: str,
    body_text: str,
    raw_content_type: str | None,
    fallback_content_type: str,
) -> tuple[str, str, str]:
    """Apply the funnel's content-type contract, including JSON sniffing."""
    content_type = (raw_content_type or fallback_content_type).lower()
    if not any(p in content_type for p in _JSON_CONTENT_PATTERNS) and _looks_like_json(body_text):
        content_type = "application/json"
    return final_url, body_text, content_type


async def _curl_cffi_request(
    url: str,
    *,
    method: str,
    payload: dict[str, object] | None,
    headers: dict[str, str],
    timeout: float,
    proxy: str | None,
    impersonate: str,
) -> tuple[str, str, str]:
    """Fetch *url* with a browser TLS fingerprint (blocking lib in a thread).

    Returns ``(final_url, text, content_type)``. A >=400 status is re-raised as
    ``httpx.HTTPStatusError`` so the caller's retry / 429 / fallback handling and
    every connector's ``except httpx.*`` handler keep working unchanged.
    """

    def _run() -> tuple[int, str, str, dict[str, str]]:
        from curl_cffi import requests as cffi_requests

        proxies = {"http": proxy, "https": proxy} if proxy else None
        response = cffi_requests.request(
            cast("Any", method),
            url,
            json=payload,
            headers=headers,
            timeout=timeout,
            impersonate=impersonate,
            allow_redirects=True,
            proxies=cast("Any", proxies),
        )
        # Lower-case keys: curl_cffi's header casing varies, and the funnel
        # below reads ``content-type`` from a plain dict.
        response_headers = {
            str(key).lower(): str(value)
            for key, value in dict(response.headers).items()
            if value is not None
        }
        return (
            response.status_code,
            str(response.url),
            response.text,
            response_headers,
        )

    try:
        status_code, final_url, body_text, response_headers = await asyncio.to_thread(_run)
    except Exception as exc:
        # curl_cffi raises its own Timeout; re-raise in the httpx vocabulary so
        # the funnel's timeout branch and connector ``except httpx.*`` handlers
        # see exactly what an httpx transport would have raised.
        from curl_cffi.requests.exceptions import Timeout as _CffiTimeout

        if isinstance(exc, _CffiTimeout):
            raise httpx.TimeoutException(
                f"Timeout fetching {url} after {timeout}s (curl_cffi/{impersonate})"
            ) from exc
        raise
    if status_code >= 400:
        request = httpx.Request(method, url)
        raise httpx.HTTPStatusError(
            f"{status_code} for {url} (curl_cffi/{impersonate})",
            request=request,
            response=httpx.Response(status_code, headers=response_headers, request=request),
        )
    return final_url, body_text, response_headers.get("content-type", "")


async def curl_cffi_is_reachable(
    url: str,
    *,
    timeout: float = 8.0,
    impersonate: str = DEFAULT_CURL_IMPERSONATE,
) -> bool:
    """Best-effort reachability probe with a browser TLS fingerprint.

    Some hosts answer 403 to the plain httpx probe used by
    ``async_url_is_reachable`` while serving the same URL to a browser
    fingerprint. This helper retries with curl_cffi (HEAD, then a ranged GET)
    and reports only whether a <400 response arrived; it never raises.

    Optional at runtime: without the ``curl_cffi`` package the import inside
    ``_curl_cffi_request`` fails and the probe returns False (historical
    behaviour for callers that only have httpx).
    """
    for method, extra_headers in (
        ("HEAD", {}),
        ("GET", {"Range": "bytes=0-0"}),
    ):
        try:
            await _curl_cffi_request(
                url,
                method=method,
                payload=None,
                headers={"User-Agent": BROWSER_UA, **extra_headers},
                timeout=timeout,
                proxy=None,
                impersonate=impersonate,
            )
            return True
        except Exception:
            continue
    return False


# ── SPA shell detection (023 S3) ──────────────────────────────────────────
SPA_SHELL_THRESHOLD: int = 8000  # bytes/chars below which text/html with no h1 is considered shell
SPA_ALLOWLIST: set[str] = {
    "grants-gov",
    "grants.gov",
    "simpler-grants",
    "simpler.grants.gov",
    "simpler",
}


def is_shell_response(content: str, content_type: str, candidates: int) -> bool:
    """Detect thin SPA shell that warrants a single PW retry.

    Conditions (all must hold):
    - candidates == 0
    - content_type starts with text/html
    - len(content) < SPA_SHELL_THRESHOLD
    - no <h1 tag in content
    """
    if candidates != 0:
        return False
    ct = (content_type or "").lower().strip()
    if not ct.startswith("text/html"):
        return False
    if len(content or "") >= SPA_SHELL_THRESHOLD:
        return False
    # h1 missing -> shell; if h1 present we have real content
    if re.search(r"<h1\b", content or "", flags=re.IGNORECASE):
        return False
    return True


async def maybe_retry_shell_with_pw(
    *,
    content: str,
    content_type: str,
    candidates: int,
    source_key: str,
    url: str,
) -> tuple[str, str, str] | None:
    """If shell detected and allowlisted and flag on, retry once via Playwright.

    Returns (final_url, new_content, new_content_type) on retry, else None.
    Exactly one PW call; gate: flag + allowlist + is_shell_response.
    """
    try:
        if not get_settings().extraction_spa_retry:
            return None
    except Exception:
        return None
    # allowlist: source_key contains grants/simpler or host matches
    sk = (source_key or "").lower()
    allow = any(token in sk for token in ("grants-gov", "grants.gov", "simpler", "simpler-grants"))
    if not allow:
        # also check url host
        try:
            host = (urlparse(url).hostname or "").lower()
            allow = any(h in host for h in ("grants.gov", "simpler.grants.gov"))
        except Exception:
            pass
    if not allow:
        return None
    if not is_shell_response(content, content_type, candidates):
        return None
    try:
        return await render_page_html(url)
    except Exception:
        return None


# Unified domain budget singleton — delegates to scraper.domain_budget single source.
_DOMAIN_BUDGET: object | None = None  # kept for test shim compatibility


def _get_budget():
    """Return the shared DomainBudgetManager singleton (single source)."""
    from app.scraper.domain_budget import get_domain_budget

    return get_domain_budget()


CHROMIUM_CONTAINER_ARGS = ["--no-sandbox", "--disable-dev-shm-usage"]
PLAYWRIGHT_BLOCKED_RESOURCE_TYPES = {"image", "media", "font"}
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)


async def launch_chromium(playwright, *, headless: bool = True):
    return await playwright.chromium.launch(headless=headless, args=CHROMIUM_CONTAINER_ARGS)


async def _poll_until_content_ready(
    page,
    content_ready: Callable[[str], bool],
    *,
    timeout_ms: int,
    poll_ms: int,
) -> None:
    """Re-read the DOM until *content_ready* accepts it or the budget expires.

    Used for pages that answer with a JS challenge shell and then reload the
    real document (Imperva/Incapsula, Cloudflare-style interstitials). The
    first read therefore fails the predicate; the loop keeps polling. Errors
    while the page navigates mid-poll are ignored: the deadline bounds the
    wait and the caller keeps whatever DOM is current after it.
    """
    deadline = asyncio.get_running_loop().time() + max(timeout_ms, 0) / 1000
    while True:
        try:
            current = await page.content()
        except Exception:
            current = ""
        if current:
            try:
                ready = bool(content_ready(current))
            except Exception:
                ready = False
            if ready:
                return
        if asyncio.get_running_loop().time() >= deadline:
            return
        try:
            await page.wait_for_timeout(poll_ms)
        except Exception:
            return


async def _scroll_until_content_ready(
    page,
    content_ready: Callable[[str], bool] | None,
    *,
    steps: int,
    step_px: int,
    wait_ms: int,
) -> None:
    """Scroll the viewport to mount lazy-rendered listings.

    Some listing widgets only mount when their container enters the viewport
    (measured on ADB/SearchStax: 0 result blocks without scrolling, 12 with).
    Stops as soon as ``content_ready`` accepts the DOM, so it never scrolls more
    than needed, and every failure is non-fatal: the caller keeps the DOM it has.
    """
    for _ in range(max(0, steps)):
        if content_ready is not None:
            try:
                if content_ready(await page.content()):
                    return
            except Exception:
                pass
        try:
            await page.mouse.wheel(0, step_px)
            await page.wait_for_timeout(wait_ms)
        except Exception:
            return


async def render_page_html(
    url: str,
    *,
    wait_until: str = "domcontentloaded",
    timeout_ms: int | None = None,
    wait_selector: str | None = None,
    wait_selector_timeout_ms: int = 8000,
    post_wait_ms: int = 500,
    user_agent: str | None = None,
    ignore_https_errors: bool = False,
    content_ready: Callable[[str], bool] | None = None,
    content_ready_timeout_ms: int = 20000,
    content_ready_poll_ms: int = 500,
    scroll_steps: int = 0,
    scroll_step_px: int = 900,
    scroll_wait_ms: int = 600,
) -> tuple[str, str, str]:
    """Render *url* in Chromium and return ``(final_url, html, content_type)``.

    Opt-in knobs (all default to the previous single-shot behaviour, so callers
    that do not pass them are unaffected):

    - ``ignore_https_errors``: accept invalid/untrusted certificates. Needed by
      sites that omit the intermediate certificate from their chain (browsers
      recover via AIA fetching, httpx/curl do not). Default ``False``.
    - ``content_ready``: predicate over the current DOM. When given, the DOM is
      re-read every ``content_ready_poll_ms`` until the predicate returns True
      or ``content_ready_timeout_ms`` elapses. This is the hook for JS
      challenges (Imperva/Incapsula shells) that reload themselves: the shell
      arrives first and the real document replaces it. Default ``None`` =
      single read, exactly as before.
    """
    from urllib.parse import urlparse

    settings = get_settings()
    parsed_url = urlparse(url)
    if parsed_url.scheme not in {"http", "https"} or _is_private_host(parsed_url.hostname or ""):
        raise ValueError(f"Blocked unsafe URL: {url}")
    request_user_agent = user_agent or settings.scraping_user_agent
    navigation_timeout_ms = timeout_ms or settings.scraping_timeout_seconds * 1000

    # Per-domain budget for Playwright — max 1 concurrent Playwright session
    # Delegates to scraper.playwright_pool.PlaywrightBrowserPool singleton (isolated per connector)
    _budget = _get_budget()
    _pw_budget_acquired = _budget.acquire("playwright")
    budget_wait_deadline = asyncio.get_running_loop().time() + min(
        30.0, max(5.0, float(settings.scraping_timeout_seconds))
    )
    while not _pw_budget_acquired and asyncio.get_running_loop().time() < budget_wait_deadline:
        await asyncio.sleep(0.1)
        _pw_budget_acquired = _budget.acquire("playwright")
    if not _pw_budget_acquired:
        raise RuntimeError(
            f"Timed out waiting for a Playwright slot for {url} — "
            f"max {_budget._max_concurrent_for('playwright')} concurrent sessions"
        )

    from playwright.async_api import async_playwright

    try:
        for attempt in range(2):
            try:
                async with async_playwright() as playwright:
                    browser = await launch_chromium(playwright)
                    try:
                        page = await browser.new_page(
                            user_agent=request_user_agent,
                            ignore_https_errors=ignore_https_errors,
                        )

                        async def _route_handler(route) -> None:
                            if route.request.resource_type in PLAYWRIGHT_BLOCKED_RESOURCE_TYPES:
                                await route.abort()
                                return
                            await route.continue_()

                        await page.route("**/*", _route_handler)
                        await page.goto(url, wait_until=wait_until, timeout=navigation_timeout_ms)
                        if wait_selector:
                            try:
                                await page.wait_for_selector(
                                    wait_selector, timeout=wait_selector_timeout_ms
                                )
                            except Exception:
                                pass
                        if post_wait_ms > 0:
                            await page.wait_for_timeout(post_wait_ms)
                        if scroll_steps > 0:
                            await _scroll_until_content_ready(
                                page,
                                content_ready,
                                steps=scroll_steps,
                                step_px=scroll_step_px,
                                wait_ms=scroll_wait_ms,
                            )
                        if content_ready is not None:
                            await _poll_until_content_ready(
                                page,
                                content_ready,
                                timeout_ms=content_ready_timeout_ms,
                                poll_ms=content_ready_poll_ms,
                            )
                        final_url = page.url
                        if _is_private_host(urlparse(final_url).hostname or ""):
                            raise ValueError(f"Blocked redirect to unsafe URL: {final_url}")
                        return final_url, await page.content(), "text/html"
                    finally:
                        await browser.close()
            except Exception as exc:
                if attempt == 0 and "Executable doesn't exist" in str(exc):
                    import subprocess
                    import sys as _sys

                    _sys.stdout.flush()
                    subprocess.run(
                        [
                            _sys.executable,
                            "-m",
                            "playwright",
                            "install",
                            "chromium",
                            "chromium-headless-shell",
                        ],
                        capture_output=True,
                        timeout=180,
                    )
                    continue
                raise RuntimeError(
                    f"Playwright/Chromium not available: {exc}. "
                    "Install with: playwright install chromium"
                ) from exc
    finally:
        if _pw_budget_acquired:
            _budget.release("playwright")

    # Defensivo: el bucle de intentos siempre retorna o lanza, pero el contrato
    # de retorno queda explícito para el analizador estático.
    raise RuntimeError(f"render_page_html exhausted retries for {url}")


def clean_text(value: str | None) -> str:
    text = html.unescape(value or "")
    text = re.sub(r"(?:[.#]?[A-Za-z][\w-]*\s*\{[^{}]*\}\s*)+", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def normalize_text(value: str | None) -> str:
    normalized = unicodedata.normalize("NFKD", html.unescape(value or ""))
    return "".join(ch for ch in normalized if not unicodedata.combining(ch)).lower()


_CLOSED_STATUS_RE = re.compile(
    r"""
    \b(
        cerrad[oa]s?
        | closed
        | finalizad[oa]s?
        | vencid[oa]s?
        | archivad[oa]s?
        | expirad[oa]s?
        | expired
        | encerrad[oa]s?
        | fechad[oa]s?
        | findad[oa]s?
        | conclu[íi]d[oa]s?
        | no\s+vigente
        | ya\s+no\s+est[aá]\s+(disponible|abierta|abierto)
        | no\s+longer\s+accepting
        | not\s+accepting\s+applications
        | applications?\s+closed
        | deadline\s+passed
        | call\s+closed
        | closed\s+call
    )\b
    """,
    re.IGNORECASE | re.VERBOSE,
)


def looks_closed_text(value: str | None) -> bool:
    """True when *value* states that a call is closed — not a 'cierre' date label."""
    text = clean_text(value)
    if not text:
        return False
    return bool(_CLOSED_STATUS_RE.search(text))


def looks_like_noise_text(value: str | None) -> bool:
    text = clean_text(value).lower()
    if not text:
        return False
    if "{" in text or "}" in text:
        return True
    return bool(
        re.search(
            r"(<style[\s\S]*?</style>|<script[\s\S]*?</script>|color:\s*white|background-color:|\.box-address|\.caja|display:\s*flex|justify-content:\s*center|font-weight:\s*bold|text-decoration:\s*underline|font-size:|padding:|margin:|border:|budgetyearscolumns|plannedopeningdate|deadlinedate|action:|action\"?:|action'?:)",
            text,
            flags=re.IGNORECASE,
        )
    )


# ── News-vs-call detection (T2b) ───────────────────────────────────────────
# Listing pages mix news posts with real calls; persisting news as
# opportunities yields items that can never have dates/funding and poisons
# backfills with junk. A candidate is news only when BOTH hold: its URL
# path carries a news-section marker AND its title+summary carry no
# call signal. Content alone never decides (a real call may live anywhere).
_NEWS_PATH_MARKERS: tuple[str, ...] = (
    "noticia",
    "noticia",
    "news",
    "novedad",
    "blog",
    "evento",
    "prensa",
    "actualidad",
)

_CALL_SIGNALS: tuple[str, ...] = (
    "convocatoria",
    "convocatori",
    "beca",
    "bolsa",
    "inscri",
    "inscrev",
    "postula",
    "aplica",
    "apply",
    "application",
    "plazo",
    "cierre",
    "deadline",
    "closing",
    "call for",
    "call-for",
    "proposals",
    "propuestas",
    "edital",
    "chamada",
    "fellowship",
    "scholarship",
    "grant",
    "subvencion",
    "subvención",
    "premio",
    "award",
    "funding",
    "financiamiento",
    "licita",
    "tender",
    "adquisicion",
    "adquisición",
)


def looks_like_news(title: str | None, summary: str | None, url: str | None) -> bool:
    """True when a candidate is a news post, not a call for proposals.

    Requires a news-section marker in the URL path plus the absence of
    any call signal in title+summary. Either condition alone is not
    enough: real calls may mention events, and news sections may (rarely)
    host a call — the call signal then saves it.
    """
    try:
        path = (urlparse(url or "").path or "").lower()
    except Exception:
        return False
    if not path or not any(marker in path for marker in _NEWS_PATH_MARKERS):
        return False
    text = normalize_text(f"{title or ''} {summary or ''}")
    return not any(signal in text for signal in _CALL_SIGNALS)


def _is_private_host(hostname: str) -> bool:
    host = hostname.lower()
    if host in {"localhost", "127.0.0.1", "0.0.0.0", "::1"}:
        return True
    if (
        host.endswith(".local")
        or host.endswith(".internal")
        or host.endswith(".lan")
        or host.endswith(".corp")
    ):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return (
            ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast
        )
    try:
        addrs = socket.getaddrinfo(host, 80)
        for family, _type, _proto, _cname, sockaddr in addrs:
            raw = sockaddr[0]
            try:
                addr = ipaddress.ip_address(raw)
            except ValueError:
                continue
            if (
                addr.is_private
                or addr.is_loopback
                or addr.is_link_local
                or addr.is_reserved
                or addr.is_multicast
            ):
                return True
    except OSError:
        pass
    return False


def is_allowed_host(url: str, allowed_domains: list[str] | tuple[str, ...] | None = None) -> bool:
    from urllib.parse import urlparse

    host = (urlparse(url).hostname or "").lower()
    if not host:
        return False
    if _is_private_host(host):
        return False
    if not allowed_domains:
        return True
    return any(host == domain or host.endswith(f".{domain}") for domain in allowed_domains)


def safe_urljoin(base_url: str, href: str | None) -> str:
    return urljoin(base_url, href or "")


def _year_guard(dt: datetime | None, allow_past: bool = False) -> datetime | None:
    """Drop dates outside the configured extraction window.

    With ``allow_past=True`` genuinely extracted past dates pass through
    (merge/backfill path, so a real 2020 close recalculates to closed)
    while far-future noise is still rejected. Live scraping keeps the
    default: both sides guarded.
    """
    if dt is None:
        return None
    try:
        s = get_settings()
        y_min = int(s.extraction_year_min)
        y_max = int(s.extraction_year_max)
    except Exception:
        y_min, y_max = 2024, 2028
    if dt.year > y_max:
        return None
    if dt.year < y_min and not allow_past:
        return None
    return dt


def extract_dates(
    text: str, allow_past: bool = False, max_chars: int = 4000
) -> tuple[datetime | None, datetime | None]:
    """Extract (open_date, close_date) from text using tier fallback + dateparser.

    Finds all date candidates via keyword-prefixed tiers and generic sweep,
    parses each with ``parse_date_text`` (dateparser DMY), filters by year
    window 2024-2028, then assigns earliest→open, latest→close. Single
    candidate → (None, that). No candidates → (None, None). With
    ``allow_past=True`` the past side of the window opens (merge/backfill);
    the future side stays guarded. ``max_chars`` bounds how much text is swept:
    an HTML page keeps the 4000-char default, while a PDF edital (whose
    cronograma sits several pages in) asks for a wider window.
    """
    if not text:
        return None, None
    _text = text[:max_chars]
    # FAPERJ (and some Brazilian editais) flatten a schedule into text and write
    # the year after a slash: "13 de março / 2027". Normalising it to the usual
    # "de <mes> de <año>" keeps every date pattern below unchanged.
    _text = re.sub(
        r"\bde\s+([^\W\d_]+)\s*/\s*(\d{4})\b",
        r"de \1 de \2",
        _text,
        flags=re.IGNORECASE,
    )
    candidates: list[datetime] = []
    seen: set[str] = set()

    # Tier patterns that capture a date string group(1)
    tier_patterns = [
        r"(?:fecha\s+(?:de\s+)?(?:\w+\s+)?(?:cierre|limite|maxima|tope))\s*[:\-]?\s*(\d{1,2}\s+de\s+[a-záéíóúñç]+\s+de\s+\d{4})",
        r"(?:fecha\s+(?:de\s+)?(?:\w+\s+)?(?:cierre|limite)\s+(?:de\s+la\s+)?(?:convocatoria|presentacion|presentación|solicitud))\s*[:\-]?\s*(\d{1,2}[/-]\d{1,2}[/-]\d{4})",
        r"(?:data\s+(?:de\s+)?encerramento|prazo\s+(?:maximo|máximo|final|)?|data\s+limite|data\s+final)\s*[:\-]?\s*(\d{1,2}[/-]\d{1,2}[/-]\d{4}|\d{1,2}\s+de\s+[a-záéíóúñç]+\s+de\s+\d{4})",
        r"(?:inscrições?|inscricao|inscrição)\s+(?:ate|até|encerram|finalizam)\s*(?:\:)?\s*(\d{1,2}[/-]\d{1,2}[/-]\d{4}|\d{1,2}\s+de\s+[a-záéíóúñç]+\s+de\s+\d{4})",
        r"(?:cierra|vence|finaliza|termina)\s+(?:el\s+)?(\d{1,2}\s+de\s+[a-záéíóúñç]+\s+de\s+\d{4})",
        r"(?:deadline|closing\s+date|submission\s+deadline|application\s+deadline|applications?\s+due|proposals?\s+due)\s*[:\-]?\s*([a-z]+\s+\d{1,2},?\s+\d{4})",
        r"(?:hasta\s+(?:el\s+)?(?:dia\s+)?)(\d{1,2}\s+de\s+[a-záéíóúñç]+\s+de\s+\d{4})",
        r"(?:postulacion|postulación|aplicacion|aplicación|envio|envío|recepcion|recepción|inscripcion|inscripción)\s+(?:hasta|cierra|finaliza)\s*(?:\:)?\s*(\d{1,2}[/-]\d{1,2}[/-]\d{4}|\d{1,2}\s+de\s+[a-záéíóúñç]+\s+de\s+\d{4})",
        r"(?:convocatoria\s+)(?:cierre|cierra|finaliza|vence)\s*[:\-]?\s*(\d{1,2}[/-]\d{1,2}[/-]\d{4})",
        r"(?:plazo\s+(?:maximo|máximo|tope|max|)?)\s*[:\-]?\s*(\d{1,2}\s+de\s+[a-záéíóúñç]+\s+de\s+\d{4})",
        r"(?:presentacion|presentación)\s+(?:de\s+)?(?:ofertas|solicitudes|propuestas)\s+(?:hasta|cierra|finaliza)\s*(?:\:)?\s*(\d{1,2}[/-]\d{1,2}[/-]\d{4})",
        r"(?:cierre|fecha\s+de\s+cierre)\s*[:\-]?\s*(\d{1,2}[/-]\d{1,2}[/-]\d{4})",
        r"(?:apertura|inicio|abre|abierta)\s*[:\-]?\s*(\d{1,2}\s+de\s+[a-záéíóúñç]+\s+de\s+\d{4}|\d{1,2}[/-]\d{1,2}[/-]\d{4})",
        r"(?:desde|del)\s+(\d{1,2}\s+de\s+[a-záéíóúñç]+\s+de\s+\d{4}|\d{1,2}[/-]\d{1,2}[/-]\d{4})",
        r"(\d{1,2}\s+(?:de\s+)?[a-záéíóúñç]+,?\s+(?:de\s+)?\d{4})",
        r"(\d{1,2}\s+de\s+[a-záéíóúñç]+\s+de\s+\d{4})",
        r"(\d{1,2}\s+de\s+[a-záéíóúñç]+\s+\d{4})",
        r"(\d{1,2}\s+[a-záéíóúñç]+\s+\d{4})",
        r"(\d{1,2}[/-]\d{1,2}[/-]\d{4})",
        r"([a-z]+\s+\d{1,2},?\s+\d{4})",
        r"(\d{4}-\d{2}-\d{2})",
    ]
    for pat in tier_patterns:
        for m in re.finditer(pat, _text, flags=re.IGNORECASE):
            raw = m.group(1).strip()
            if raw.lower() in seen:
                continue
            seen.add(raw.lower())
            parsed = parse_date_text(raw, allow_past=allow_past)
            parsed = _year_guard(parsed, allow_past=allow_past)
            if parsed and parsed not in candidates:
                candidates.append(parsed)

    # Generic desde...hasta explicit pair fallback (permissive month form)
    hasta_match = re.search(
        r"desde\s+(\d{1,2}\s+(?:de\s+)?[a-záéíóúñç]+\s+(?:de\s+)?\d{4}|\d{1,2}[/-]\d{1,2}[/-]\d{4})\s+(?:hasta|al)\s+(\d{1,2}\s+(?:de\s+)?[a-záéíóúñç]+\s+(?:de\s+)?\d{4}|\d{1,2}[/-]\d{1,2}[/-]\d{4})",
        _text,
        flags=re.IGNORECASE,
    )
    if hasta_match:
        for idx in (1, 2):
            raw = hasta_match.group(idx).strip()
            p = _year_guard(parse_date_text(raw, allow_past=allow_past), allow_past=allow_past)
            if p and p not in candidates:
                candidates.append(p)

    if not candidates:
        return None, None
    candidates.sort()
    if len(candidates) == 1:
        return None, candidates[0]
    return candidates[0], candidates[-1]


def extract_close_date(text: str, allow_past: bool = False) -> datetime | None:
    """Wrapper over extract_dates — returns close_date (latest).

    ``allow_past`` opens only the past side of the year window (merge /
    backfill path); live scraping keeps the default guard on both sides.
    """
    if not text:
        return None
    # Fast tier-1 path preserved for backward compat precision, then fallback to tuple
    _text = text[:3000]
    labeled = re.search(
        rf"(?:cierre|fecha\s+de\s+cierre|deadline|closing\s+date|submission\s+deadline)\s*[:\-]?\s*({_DATE_VALUE_ALT})",
        _text,
        flags=re.IGNORECASE,
    )
    if labeled:
        parsed = _year_guard(
            parse_date_text(labeled.group(1), allow_past=allow_past), allow_past=allow_past
        )
        if parsed:
            return parsed
    tier1 = [
        r"(?:fecha\s+(?:de\s+)?(?:\w+\s+)?(?:cierre|limite|maxima|tope))\s*[:\-]?\s*(\d{1,2}\s+de\s+[a-z]+\s+de\s+\d{4})",
        r"(?:fecha\s+(?:de\s+)?(?:\w+\s+)?(?:cierre|limite)\s+(?:de\s+la\s+)?(?:convocatoria|presentacion|presentación|solicitud))\s*[:\-]?\s*(\d{1,2}[/-]\d{1,2}[/-]\d{4})",
        r"(?:data\s+(?:de\s+)?encerramento|prazo\s+(?:maximo|máximo|final|)?|data\s+limite|data\s+final)\s*[:\-]?\s*(\d{1,2}[/-]\d{1,2}[/-]\d{4}|\d{1,2}\s+de\s+[a-z]+\s+de\s+\d{4})",
        r"(?:inscrições?|inscricao|inscrição)\s+(?:ate|até|encerram|finalizam)\s*(?:\:)?\s*(\d{1,2}[/-]\d{1,2}[/-]\d{4}|\d{1,2}\s+de\s+[a-z]+\s+de\s+\d{4})",
        r"(?:cierra|vence|finaliza|termina)\s+(?:el\s+)?(\d{1,2}\s+de\s+[a-z]+\s+de\s+\d{4})",
        r"(?:deadline|closing\s+date|submission\s+deadline|application\s+deadline|applications?\s+due|proposals?\s+due)\s*[:\-]?\s*([a-z]+\s+\d{1,2},?\s+\d{4})",
        r"(?:hasta\s+(?:el\s+)?(?:dia\s+)?)(\d{1,2}\s+de\s+[a-z]+\s+de\s+\d{4})",
        r"(?:postulacion|postulación|aplicacion|aplicación|envio|envío|recepcion|recepción|inscripcion|inscripción)\s+(?:hasta|cierra|finaliza)\s*(?:\:)?\s*(\d{1,2}[/-]\d{1,2}[/-]\d{4}|\d{1,2}\s+de\s+[a-z]+\s+de\s+\d{4})",
        r"(?:convocatoria\s+)(?:cierre|cierra|finaliza|vence)\s*[:\-]?\s*(\d{1,2}[/-]\d{1,2}[/-]\d{4})",
        r"(?:plazo\s+(?:maximo|máximo|tope|max|)?)\s*[:\-]?\s*(\d{1,2}\s+de\s+[a-z]+\s+de\s+\d{4})",
        r"(?:presentacion|presentación)\s+(?:de\s+)?(?:ofertas|solicitudes|propuestas)\s+(?:hasta|cierra|finaliza)\s*(?:\:)?\s*(\d{1,2}[/-]\d{1,2}[/-]\d{4})",
        r"(?:cierre|fecha\s+de\s+cierre)\s*[:\-]?\s*(\d{1,2}[/-]\d{1,2}[/-]\d{4})",
    ]
    for pattern in tier1:
        match = re.search(pattern, _text, flags=re.IGNORECASE)
        if match:
            parsed = _year_guard(
                parse_date_text(match.group(1), allow_past=allow_past), allow_past=allow_past
            )
            if parsed:
                return parsed
    # fallback to tuple
    _, close = extract_dates(text, allow_past=allow_past)
    return close


def extract_open_date(text: str, allow_past: bool = False) -> datetime | None:
    """Extract the opening/publication date of a call.

    Mirrors :func:`extract_close_date`: tier-1 labelled Spanish/English/
    Portuguese opening patterns first (higher precision), then falls back to
    the earliest candidate found by :func:`extract_dates`. ``allow_past``
    opens only the past side of the year window (merge/backfill path).
    """
    if not text:
        return None
    _text = text[:3000]
    for pattern in _OPEN_DATE_PATTERNS:
        match = pattern.search(_text)
        if match:
            parsed = _year_guard(
                parse_date_text(match.group(1), allow_past=allow_past), allow_past=allow_past
            )
            if parsed:
                return parsed
    open_date, _ = extract_dates(text, allow_past=allow_past)
    return open_date


def _parse_spanish_month(
    text: str, month_group: int, day_group: int, year_group: int, match
) -> datetime | None:
    """Try to parse a Spanish date using the module-level month map."""
    month = _SPANISH_MONTHS.get(match.group(month_group).lower())
    if month is None:
        return None
    try:
        return datetime(int(match.group(year_group)), month, int(match.group(day_group)))
    except ValueError:
        return None


# dateparser ships no type information, so the cached handle stays Any: typing
# it as object turns every ``module.parse(...)`` call into an attribute error.
_DATEPARSER_STATE: dict[str, Any] = {}


def _load_dateparser() -> Any:
    """Return the dateparser module, or None if it is not installed.

    dateparser is a declared dependency and the primary parser for the
    Spanish/Portuguese date forms these sources use; the regex tiers below are
    only a reduced fallback. A missing install used to be swallowed silently,
    which degraded every date in the pipeline with no signal, so warn once.
    """
    if "module" not in _DATEPARSER_STATE:
        try:
            import dateparser as _dp

            _DATEPARSER_STATE["module"] = _dp
        except ImportError:
            import logging

            logging.getLogger(__name__).warning(
                "dateparser is not installed; date extraction is running on the "
                "reduced regex fallback only. Install it to restore full coverage."
            )
            _DATEPARSER_STATE["module"] = None
    return _DATEPARSER_STATE["module"]


# E19: trailing time-of-day junk on an otherwise clean date line, e.g. the
# Novo Nordisk close line "25 January 2027 2:00pm (Copenhagen time)".
# Stripped only as a second chance when the full value yields no date, so
# existing parses are byte-identical.
_DATE_TIME_SUFFIX = re.compile(
    r"\s+\d{1,2}:\d{2}(?::\d{2})?\s*(?:am|pm|hrs?)?\s*(\([^)]*\))?\s*$",
    flags=re.IGNORECASE,
)
_PAREN_SUFFIX = re.compile(r"\s*\([^)]*\)\s*$")


def parse_date_text(text: str | None, allow_past: bool = False) -> datetime | None:
    """Parse a date, tolerating a trailing time/parenthetical suffix.

    The full value is tried first (unchanged behavior); when it yields no
    date, one retry runs on the value with a trailing ``2:00pm
    (Copenhagen time)``-style suffix removed, so detail lines that append
    the hour to the date still fill open/close. ``allow_past`` opens only
    the past side of the year window (merge/backfill path).
    """
    value = clean_text(text)
    if not value:
        return None
    parsed = _parse_date_text_value(value, allow_past=allow_past)
    if parsed is not None:
        return parsed
    stripped = _PAREN_SUFFIX.sub("", _DATE_TIME_SUFFIX.sub("", value)).strip()
    if stripped and stripped != value:
        return _parse_date_text_value(stripped, allow_past=allow_past)
    return None


def _parse_date_text_value(value: str, allow_past: bool = False) -> datetime | None:
    # Unambiguous ISO (YYYY-MM-DD) first: dateparser with DATE_ORDER=DMY
    # otherwise reads "2026-04-01" as 4 January.
    iso_match = _ISO_DATE.search(value)
    if iso_match and iso_match.start() <= 1:
        try:
            parsed = _year_guard(
                datetime.strptime(iso_match.group(1), "%Y-%m-%d"), allow_past=allow_past
            )
            if parsed:
                return parsed
        except ValueError:
            pass
    # Primary: dateparser DMY es/en/pt
    try:
        _dp = _load_dateparser()
        if _dp is None:
            raise ModuleNotFoundError("dateparser")

        dp = _dp.parse(
            value,
            languages=["es", "en", "pt"],
            settings={"DATE_ORDER": "DMY", "PREFER_DAY_OF_MONTH": "first"},
        )
        if dp is not None:
            # normalize to naive datetime, guard year
            dp_naive = dp.replace(tzinfo=None) if dp.tzinfo else dp
            guarded = _year_guard(dp_naive, allow_past=allow_past)
            if guarded:
                return guarded
            # year outside window → fall through to allow None, don't return unguarded
            return None
    except Exception:
        pass
    # Fallback regex (kept for deterministic offline path)
    # 1. ISO format: 2027-06-30
    iso_match = _ISO_DATE.search(value)
    if iso_match:
        try:
            return _year_guard(
                datetime.strptime(iso_match.group(1), "%Y-%m-%d"), allow_past=allow_past
            )
        except ValueError:
            pass
    # 2. Slash format: 30/06/2027 or 06/30/2027.
    # DMY first: sources are predominantly es/pt, and an ambiguous date such as
    # 01/04/2026 must read as 1 April, matching the DATE_ORDER=DMY above.
    slash_match = _SLASH_DATE.search(value)
    if slash_match:
        for fmt in ("%d/%m/%Y", "%m/%d/%Y"):
            try:
                return _year_guard(
                    datetime.strptime(slash_match.group(1), fmt), allow_past=allow_past
                )
            except ValueError:
                continue
    # 2b. Dash format read as DMY: 15-03-2026 (MDY only as a salvage pass)
    dash_match = _DASH_DATE.search(value)
    if dash_match:
        for fmt in ("%d-%m-%Y", "%m-%d-%Y"):
            try:
                return _year_guard(
                    datetime.strptime(dash_match.group(1), fmt), allow_past=allow_past
                )
            except ValueError:
                continue
    # 3. English: "June 30, 2027" or "Jun 30, 2027"
    eng_match = _ENGLISH_DATE.search(value)
    if eng_match:
        candidate = f"{eng_match.group(1).title()} {eng_match.group(2)}, {eng_match.group(3)}"
        for fmt in ("%B %d, %Y", "%b %d, %Y"):
            try:
                return _year_guard(datetime.strptime(candidate, fmt), allow_past=allow_past)
            except ValueError:
                continue
    # 4. Spanish comma: "junio 30, 2027"
    es_comma = _SPANISH_DATE_COMMA.search(value)
    if es_comma:
        result = _parse_spanish_month(value, 1, 2, 3, es_comma)
        if result:
            return _year_guard(result, allow_past=allow_past)
    # 5. Spanish day-month-year with optional "de": "30 de junio de 2027", "30 abril 2026"
    es_flex = _SPANISH_DATE_FLEX.search(value)
    if es_flex:
        result = _parse_spanish_month(value, 2, 1, 3, es_flex)
        if result:
            return _year_guard(result, allow_past=allow_past)
    return None


def extract_funding_amount(text: str) -> str | None:
    """Extract a funding amount from text using Spanish & English patterns.

    Tries keyword-prefixed patterns first (higher precision), then falls
    back to any amount-looking text. Returns the raw amount string or None.
    """
    if not text:
        return None
    _text = text[:3000]

    # ── Tier 1: Keyword-prefixed patterns ──────────────────────────────
    tier1 = [
        # Spanish: "financiamiento: USD 500.000"
        r"(?:financiamiento|presupuesto|monto|valor|recursos|fondos|aporte|subvencion|subvención|inversion|inversión|total|cuantía)\s*(?:maximo|máximo|total|estimado|disponible|asignado|solicitado)?\s*[:\-]?\s*([\w\s.$€£,]+?\d[\d.,\s]*(?:million|millón|millones|m|k|usd|cop|eur)?)",
        # English: "budget: USD 500,000"
        r"(?:budget|funding|grant\s+amount|award\s+amount|total\s+funding|project\s+budget|max\s+funding)\s*[:\-]?\s*([\w\s.$€£,]+?\d[\d.,\s]*(?:million|m|k|usd|cop|eur)?)",
        # Spanish: "hasta USD 500.000"
        r"(?:hasta|de\s+hasta|por\s+hasta)\s*([\w\s.$€£]*\d[\d.,]+\s*(?:USD|EUR|COP|usd|eur|cop)?)",
        # English: "up to USD 500,000"
        r"(?:up\s+to|of\s+up\s+to)\s*([\w\s.$€£]*\d[\d.,]+\s*(?:USD|EUR|COP|usd|eur|cop)?)",
        # Portuguese: "investimento: R$ 500.000" / "valor: R$ 500.000"
        r"(?:investimento|valor|recursos|aporte|orçamento|orçamento|custeio|subvenção|subvencao)\s*(?:total|estimado|disponivel|disponível|maximo|máximo|solicitado)?\s*[:\-]?\s*([\w\s.$€£,]+?\d[\d.,\s]*(?:million|milhão|milhões|mil|m|k|brl|usd|eur)?)",
        # Portuguese: "bolsa: R$ 5.000,00" (scholarship/stipend patterns)
        r"(?:bolsa|auxilio|auxílio|ajuda\s+de\s+custo|salário|salario|stipend)\s*(?::|de|)\s*(R?\$[\s\d.,]+)",
    ]
    for pattern in tier1:
        match = re.search(pattern, _text, flags=re.IGNORECASE)
        if match:
            result = match.group(1).strip()
            if result:
                return result

    # ── Tier 2: Any currency amount with known prefix/suffix ───────────
    tier2 = [
        r"(USD\s*[\d.,]{3,})",
        r"(EUR\s*[\d.,]{3,})",
        r"(COP\s*[\d.,]{3,})",
        r"(BRL\s*[\d.,]{3,})",
        r"(GBP\s*[\d.,]{3,})",
        # E19: Danish krone with optional magnitude ("DKK 10 million per grant").
        r"(DKK\s*\d[\d.,]*\s*(?:millions?|millones?|mil\b|m\b|k\b)?)",
        r"(€\s*[\d.,]{3,})",
        r"(£\s*[\d.,]{3,})",
        r"(R\$\s*[\d.,]{3,})",
        r"(BRL\s*[\d.,]{3,})",
        r"(COP\s*[\$\s]*[\d.,]{3,})",
        r"\$(\d[\d.,]{2,}\s*(?:COP|USD|EUR)?)",
    ]
    for pattern in tier2:
        match = re.search(pattern, _text, flags=re.IGNORECASE)
        if match:
            result = match.group(1).strip()
            # Reject single/double-digit values (likely page numbers, counts)
            digits_only = re.sub(r"[^\d]", "", result)
            if (
                digits_only
                and int(digits_only) < 500
                and not re.search(r"(?:USD|EUR|COP|BRL|GBP|DKK)", result, re.IGNORECASE)
            ):
                continue
            return result

    return None


# ── Funding normalization ─────────────────────────────────────────────────

# Matched against normalize_text() output, so patterns are accent-free.
# Ordered most-specific-first: "mil millones" must win over "millones"/"mil".
_FUNDING_MAGNITUDES: tuple[tuple[str, float], ...] = (
    (r"mil\s+millones|mil\s+milhoes|billion|billon|bilhoes|bilhao", 1e9),
    (r"millones|millon|milhoes|milhao|million", 1e6),
    (r"\bmil\b|thousand", 1e3),
)

# ISO currency detection, most-specific-first. A bare "$" or an unqualified
# "pesos" is deliberately absent: the country/URL-based inference downstream
# resolves those, and guessing here would be wrong more often than right.
_FUNDING_CURRENCIES: tuple[tuple[str, str], ...] = (
    ("BRL", r"r\$|\breais\b|\bbrl\b"),
    ("COP", r"pesos?\s+colombianos?|\bcop\b|col\$"),
    ("MXN", r"pesos?\s+mexicanos?|\bmxn\b|mx\$"),
    ("CLP", r"pesos?\s+chilenos?|\bclp\b"),
    ("ARS", r"pesos?\s+argentinos?|\bars\b"),
    ("UYU", r"pesos?\s+uruguayos?|\buyu\b"),
    ("PEN", r"\bsoles\b|\bpen\b|s/\."),
    ("EUR", r"€|\beuros?\b|\beur\b"),
    ("GBP", r"£|\blibras?\b|\bgbp\b"),
    # E19: Danish krone (Novo Nordisk Foundation sidebar "DKK 10 million").
    ("DKK", r"\bdkk\b|danish\s+kroner?|danish\s+crowns?"),
    ("USD", r"\busd\b|us\$|\bdolares?\b|\bdollars?\b"),
)

_FUNDING_NUMBER = re.compile(r"\d[\d.,]*\d|\d")
_FUNDING_THOUSANDS_COMMA = re.compile(r"\d{1,3}(?:,\d{3})+")
_FUNDING_THOUSANDS_DOT = re.compile(r"\d{1,3}(?:\.\d{3})+")
# A range continuation immediately after the matched raw amount, e.g. the
# "- 1,000,000" in "USD 100,000 - 1,000,000".
_FUNDING_RANGE_TAIL = re.compile(
    r"^\s*(?:-|–|—|a|to|hasta|ate|até|y)\s*"
    r"(?:(?:USD|EUR|COP|BRL|GBP|MXN|CLP|PEN|ARS|UYU|R\$|US\$|\$|€|£)\s*)?\d[\d.,]*",
    flags=re.IGNORECASE,
)
_FUNDING_CONTEXT_AFTER = 48
_FUNDING_CONTEXT_BEFORE = 16


def _funding_number_to_float(token: str) -> float | None:
    """Convert one numeric token to a float, honouring both locale styles.

    ``50,000.00`` (en) and ``50.000,00`` (es) both yield ``50000.0``. When
    both separators appear, the last one is the decimal separator.
    """
    value = token.strip()
    if not value or not any(ch.isdigit() for ch in value):
        return None
    last_dot = value.rfind(".")
    last_comma = value.rfind(",")
    if last_dot >= 0 and last_comma >= 0:
        if last_dot > last_comma:
            value = value.replace(",", "")
        else:
            value = value.replace(".", "").replace(",", ".")
    elif last_comma >= 0:
        if _FUNDING_THOUSANDS_COMMA.fullmatch(value):
            value = value.replace(",", "")
        else:
            value = value.replace(",", ".")
    elif last_dot >= 0 and _FUNDING_THOUSANDS_DOT.fullmatch(value):
        value = value.replace(".", "")
    try:
        return float(value)
    except ValueError:
        return None


def _apply_funding_magnitude(value: float, normalized_context: str) -> float:
    """Scale a bare number by a nearby magnitude word (mil / millones / billion).

    The guards keep an already-scaled figure from being multiplied again, so
    "2.500.000 milhões" stays 2_500_000 rather than exploding.
    """
    for pattern, multiplier in _FUNDING_MAGNITUDES:
        if not re.search(pattern, normalized_context):
            continue
        if multiplier >= 1e6 and value >= 1000:
            return value
        if multiplier == 1e3 and value >= 1e6:
            return value
        return value * multiplier
    return value


def _detect_funding_currency(normalized_context: str) -> str | None:
    """Return the ISO 4217 code implied by the context, or None if ambiguous."""
    for iso_code, pattern in _FUNDING_CURRENCIES:
        if re.search(pattern, normalized_context):
            return iso_code
    return None


def extract_funding_details(text: str) -> tuple[str | None, float | None, str | None]:
    """Extract ``(raw, value, currency_iso)`` for a funding amount.

    ``raw`` comes from :func:`extract_funding_amount` (extended to cover the
    whole range when the amount is the low end of one). ``value`` is the
    numeric amount — the maximum for a range, since that is the headline
    "up to" figure. ``currency_iso`` is None when the text is ambiguous
    (bare ``$``, unqualified "pesos"); country-based inference downstream
    resolves those. Returns ``(None, None, None)`` when nothing is found.
    """
    if not text or not isinstance(text, str):
        return None, None, None
    try:
        raw = extract_funding_amount(text)
    except Exception:
        return None, None, None
    if not raw:
        return None, None, None

    source = text[:3000]
    start = source.find(raw)
    if start < 0:
        start = source.lower().find(raw.lower())
    if start >= 0:
        end = start + len(raw)
        tail = _FUNDING_RANGE_TAIL.match(source[end:])
        if tail:
            end += tail.end()
            raw = source[start:end].strip() or raw
        context = source[max(0, start - _FUNDING_CONTEXT_BEFORE) : end + _FUNDING_CONTEXT_AFTER]
    else:
        context = raw

    normalized = normalize_text(context)
    numbers = [
        parsed
        for parsed in (_funding_number_to_float(m.group(0)) for m in _FUNDING_NUMBER.finditer(raw))
        if parsed is not None
    ]
    value = _apply_funding_magnitude(max(numbers), normalized) if numbers else None
    return raw, value, _detect_funding_currency(normalized)


# ── E19 targeted detail parsers (host-gated, zero blast radius) ─────────────

_NOVO_HOST_MARKER = "novonordiskfonden.dk"
_FONDO_HOST_MARKER = "fondoemprender.com"
_UNITAR_HOST_MARKER = "event.unitar.org"


def extract_fondo_detail_fields(html: str) -> dict[str, object]:
    """Parse a Fondo Emprender call page (``fondoemprender.com`` SSR HTML).

    The ficha carries an ``h2`` ``Fechas`` block whose rows read
    ``Apertura: 20 de mayo de 2026`` / ``Cierre: 19 de junio de 2026``,
    plus a ``Recursos Asignados`` heading whose next ``h2`` sibling holds
    the amount (``$1.050.000.000`` — bare ``$``, so currency stays None and
    Colombia resolves it downstream). Returns the five field keys with
    ``None`` defaults; merging stays gap-fill-only in the callers (mirror
    of ``_update_opportunity``). Never raises.
    """
    result: dict[str, object] = {
        "open_date": None,
        "close_date": None,
        "funding_amount_raw": None,
        "funding_amount_value": None,
        "funding_amount_currency": None,
    }
    if not html or not isinstance(html, str):
        return result
    try:
        from selectolax.lexbor import LexborHTMLParser as HTMLParser

        heads = [clean_text(node.text()) for node in HTMLParser(html).css("h2")]
        for index, head in enumerate(heads):
            lowered = normalize_text(head)
            if "apertura" in lowered and result["open_date"] is None:
                date_part = head.split(":", 1)[1] if ":" in head else head
                parsed = parse_date_text(date_part)
                if parsed is not None:
                    result["open_date"] = parsed
            elif "cierre" in lowered and result["close_date"] is None:
                date_part = head.split(":", 1)[1] if ":" in head else head
                parsed = parse_date_text(date_part)
                if parsed is not None:
                    result["close_date"] = parsed
            elif "recursos asignados" in lowered and result["funding_amount_value"] is None:
                sibling = heads[index + 1] if index + 1 < len(heads) else ""
                if sibling.strip():
                    _, value, currency = extract_funding_details(sibling)
                    if value is not None:
                        result["funding_amount_raw"] = sibling.strip()[:200]
                        result["funding_amount_value"] = value
                        result["funding_amount_currency"] = currency
    except Exception:
        return result
    return result


_UNITAR_DEADLINE_RE = re.compile(r"deadline\s*:?\s*(\d{1,2}\s+[A-Za-z]+\s+\d{4})", re.IGNORECASE)
_UNITAR_DATE_RANGE_RE = re.compile(
    r"\bdate\s*:?\s*(\d{1,2}\s+[A-Za-z]+\s+\d{4})\s*(?:-|–|—|to)\s*"
    r"(\d{1,2}\s+[A-Za-z]+\s+\d{4})",
    re.IGNORECASE,
)
_UNITAR_PRICE_RE = re.compile(r"price\s*:?\s*(\$[\d.,]+)", re.IGNORECASE)


def extract_unitar_detail_fields(html: str) -> dict[str, object]:
    """Parse a UNITAR course ficha (``event.unitar.org`` SSR HTML).

    The ficha carries flat label/value pairs — ``Type`` (``Course``),
    ``Deadline 7 Oct 2026``, ``Date 12 Oct 2026 - 1 Nov 2026``,
    ``Duration 3 Weeks`` and ``Price $600.00`` (forensic E21, stable
    across sampled fichas). ``Deadline`` maps to ``close_date``; the
    ``Date`` range start/end map to ``open_date``/``close_date`` but
    gap-fill only, so an explicit Deadline keeps ``close_date``. Older
    fichas carry the deadline in a ``field-event-deadline-regist``
    container instead (past values like ``27 Apr 2020``, parsed with
    ``allow_past`` so a real past close recalculates to closed) —
    likewise gap-fill only.
    ``Price`` maps to funding via ``extract_funding_details``; a parsed
    bare ``$`` (value set, currency None) records as USD — product
    decision: UNITAR bills in dollars, strictly scoped to this host
    (the global E19 no-persist-without-currency rule holds elsewhere).
    Self-paced courses may carry no ``Deadline``/``Date``/``Price``
    at all: the keys then stay None (pure gap-fill, never
    fabricated). Returns the five field keys; merging stays
    gap-fill-only in the callers. Never raises.
    """
    result: dict[str, object] = {
        "open_date": None,
        "close_date": None,
        "funding_amount_raw": None,
        "funding_amount_value": None,
        "funding_amount_currency": None,
    }
    if not html or not isinstance(html, str):
        return result
    try:
        try:
            from selectolax.lexbor import LexborHTMLParser as HTMLParser

            tree = HTMLParser(html)
            node = tree.css_first("main") or tree.css_first("article") or tree.css_first("body")
            visible = clean_text(node.text()) if node is not None else ""
        except Exception:
            visible = ""
        if not visible:
            visible = clean_text(html)
        deadline = _UNITAR_DEADLINE_RE.search(visible)
        if deadline:
            parsed = parse_date_text(deadline.group(1))
            if parsed is not None:
                result["close_date"] = parsed
        if result["close_date"] is None:
            # Drupal container fallback: older fichas carry the deadline in
            # a field-event-deadline-regist node whose label/value live in
            # separate divs (flat sweep misses it) with past values such as
            # "27 Apr 2020", optionally with a trailing hour. Parsed with
            # allow_past so a real past close recalculates to closed;
            # gap-fill only, never overwrites an explicit Deadline.
            try:
                from selectolax.lexbor import LexborHTMLParser as HTMLParser

                reg_node = HTMLParser(html).css_first('[class*="field-event-deadline-regist"]')
                if reg_node is not None:
                    raw_value = re.sub(
                        r"(?i)^deadline\s*:?\s*",
                        "",
                        clean_text(reg_node.text()),
                    ).strip()
                    parsed = parse_date_text(raw_value, allow_past=True)
                    if parsed is not None:
                        result["close_date"] = parsed
            except Exception:
                pass
        date_range = _UNITAR_DATE_RANGE_RE.search(visible)
        if date_range:
            start = parse_date_text(date_range.group(1))
            if start is not None and result["open_date"] is None:
                result["open_date"] = start
            end = parse_date_text(date_range.group(2))
            if end is not None and result["close_date"] is None:
                result["close_date"] = end
        price = _UNITAR_PRICE_RE.search(visible)
        if price:
            _, value, currency = extract_funding_details(price.group(0))
            if value is not None:
                # Product decision: UNITAR bills in dollars, so a bare-$ Price
                # on an event.unitar.org ficha records as USD. Strictly scoped
                # to this host; the global E19 rule holds elsewhere.
                if currency is None:
                    currency = "USD"
                result["funding_amount_raw"] = price.group(1).strip()[:200]
                result["funding_amount_value"] = value
                result["funding_amount_currency"] = currency
    except Exception:
        return result
    return result


# ── Narrative section extraction ──────────────────────────────────────────

_ELIGIBILITY_LABELS: tuple[str, ...] = (
    "quién puede participar",
    "quienes pueden participar",
    "dirigido a",
    "perfil del participante",
    "población objetivo",
    "beneficiarios",
    "criterios de elegibilidad",
    "elegibilidad",
    "who can apply",
    "eligible applicants",
    "who is eligible",
    "eligibility",
    "quem pode participar",
    "público-alvo",
)

_REQUIREMENTS_LABELS: tuple[str, ...] = (
    "requisitos de participación",
    "condiciones de participación",
    "requisitos mínimos",
    "requisitos obrigatórios",
    "requisitos",
    "eligibility requirements",
    "requirements",
)

_DOCUMENTS_LABELS: tuple[str, ...] = (
    "documentos requeridos",
    "documentos a presentar",
    "documentos necesarios",
    "documentos necessários",
    "documentación",
    "anexos",
    "required documents",
    "documentation",
)

_EVALUATION_LABELS: tuple[str, ...] = (
    "criterios de evaluación",
    "criterios de selección",
    "criterios de calificación",
    "evaluación de propuestas",
    "evaluation criteria",
    "selection criteria",
    "assessment criteria",
    "critérios de avaliação",
)

_RESTRICTIONS_LABELS: tuple[str, ...] = (
    "restricciones",
    "no podrán participar",
    "no aplica",
    "exclusiones",
    "inhabilidades",
    "limitaciones",
    "restrictions",
    "exclusions",
    "ineligible",
    "not eligible",
    "restrições",
)

# Every known heading, used to detect where a captured section must stop.
_SECTION_HEADINGS: tuple[str, ...] = tuple(
    dict.fromkeys(
        normalize_text(label)
        for label in (
            *_ELIGIBILITY_LABELS,
            *_REQUIREMENTS_LABELS,
            *_DOCUMENTS_LABELS,
            *_EVALUATION_LABELS,
            *_RESTRICTIONS_LABELS,
        )
    )
)

# Bullet / enumeration marker at a line start or after whitespace.
_ITEM_SPLIT = re.compile(
    r"(?:^|\n|(?<=\s))"
    r"(?:[•▪·‣◦*]|[-–—](?=\s)|\(?(?:\d{1,2}|[a-z]|i{2,3}|iv|vi{1,3}|ix|xi{0,2})[.)])"
    r"\s+",
    flags=re.IGNORECASE | re.MULTILINE,
)
_SENTENCE_SPLIT = re.compile(r"(?<=[.;!?])\s+")
_PARAGRAPH_BREAK = re.compile(r"\n[^\S\n]*\n")
_LEADING_SEPARATORS = re.compile(r"^[\s:;.?!¿»\u2013\u2014]+")
_ITEM_TRIM = re.compile(r"^[\s\-–—•▪·‣◦*)\].]+|[\s;,:]+$")

_SECTION_MIN_ITEM_CHARS = 3


def _normalized_with_offsets(text: str) -> tuple[str, list[int]]:
    """Accent-folded lowercase view of ``text`` plus a per-char index map.

    Mirrors :func:`normalize_text` character by character so a match found in
    the normalized view can be mapped back to the original slice.
    """
    folded: list[str] = []
    offsets: list[int] = []
    for index, char in enumerate(text):
        for piece in unicodedata.normalize("NFKD", char):
            if unicodedata.combining(piece):
                continue
            folded.append(piece.lower())
            offsets.append(index)
    return "".join(folded), offsets


def _split_section_items(content: str) -> list[str]:
    """Split section content on bullet markers, else on sentence boundaries."""
    parts = [part for part in _ITEM_SPLIT.split(content) if part and part.strip()]
    if len(parts) < 2:
        parts = [part for part in _SENTENCE_SPLIT.split(content) if part and part.strip()]
    return parts


def extract_labeled_section(
    text: str,
    labels: Sequence[str],
    *,
    max_items: int = 12,
    max_chars: int = 400,
) -> list[str]:
    """Extract the list of items that follow a labelled heading.

    Matching is case- and accent-insensitive. The captured content runs from
    the label to the next known section heading, a paragraph break, or
    ``max_chars`` — whichever comes first. It is then split into items on
    bullet/enumeration markers when present and on sentence boundaries
    otherwise. Returns ``[]`` when the label is absent or nothing survives
    the noise/length filters.
    """
    if not text or not isinstance(text, str) or not labels:
        return []
    try:
        source = html.unescape(text)
        folded, offsets = _normalized_with_offsets(source)
        if not folded:
            return []

        normalized_labels = [normalize_text(label) for label in labels if label]
        best: tuple[int, int] | None = None
        for label in normalized_labels:
            position = folded.find(label)
            if position < 0:
                continue
            # Earliest occurrence wins; on a tie prefer the more specific label.
            if best is None or position < best[0] or (position == best[0] and len(label) > best[1]):
                best = (position, len(label))
        if best is None:
            return []

        start = best[0] + best[1]
        leading = _LEADING_SEPARATORS.match(folded[start:])
        if leading:
            start += leading.end()
        end = min(len(folded), start + max_chars)

        own_labels = set(normalized_labels)
        for heading in _SECTION_HEADINGS:
            if heading in own_labels:
                continue
            # +1 so content that itself opens with a heading phrase (e.g.
            # "No podrán participar ...") is not truncated to nothing.
            position = folded.find(heading, start + 1, end)
            if position > start:
                end = position
        paragraph = _PARAGRAPH_BREAK.search(folded, start, end)
        if paragraph:
            end = paragraph.start()
        if end <= start:
            return []

        content = source[offsets[start] : offsets[end] if end < len(offsets) else len(source)]
        content = content[:max_chars]

        items: list[str] = []
        seen: set[str] = set()
        for part in _split_section_items(content):
            item = clean_text(_ITEM_TRIM.sub("", part))
            if len(item) < _SECTION_MIN_ITEM_CHARS or len(item) > max_chars:
                continue
            if looks_like_noise_text(item):
                continue
            key = normalize_text(item)
            if key in seen:
                continue
            seen.add(key)
            items.append(item)
            if len(items) >= max_items:
                break
        return items
    except Exception:
        return []


def extract_eligibility(text: str) -> list[str]:
    """Who may apply to the call."""
    return extract_labeled_section(text, _ELIGIBILITY_LABELS)


def extract_requirements(text: str) -> list[str]:
    """Participation requirements."""
    return extract_labeled_section(text, _REQUIREMENTS_LABELS)


def extract_documents_required(text: str) -> list[str]:
    """Documents an applicant must submit."""
    return extract_labeled_section(text, _DOCUMENTS_LABELS)


def extract_evaluation_criteria(text: str) -> list[str]:
    """Criteria used to evaluate or select proposals."""
    return extract_labeled_section(text, _EVALUATION_LABELS)


def extract_restrictions(text: str) -> list[str]:
    """Exclusions, restrictions and disqualifying conditions."""
    return extract_labeled_section(text, _RESTRICTIONS_LABELS)


# ── Application URL detection ─────────────────────────────────────────────

# Accent-free stems, matched against normalize_text() output.
_APPLY_KEYWORDS: tuple[str, ...] = (
    "postul",
    "aplica",
    "inscrib",
    "inscri",
    "inscrev",
    "registrar",
    "participar",
    "convocatoria abierta",
    "formulario",
    "apply",
    "submit",
    "application",
    "register",
    "candidat",
)

# Hosts that only ever serve application forms — trusted across domains.
_FORM_HOSTS: tuple[str, ...] = (
    "docs.google.com/forms",
    "forms.gle",
    "forms.office.com",
    "typeform.com",
    "surveymonkey",
    "jotform",
    "smapply",
    "submittable",
    "fluidreview",
)

_SKIPPED_HREF_SCHEMES: tuple[str, ...] = ("mailto:", "tel:", "javascript:", "#")

# Two-level public suffixes common in LatAm, so "fondo.gov.co" is not read as
# the registrable domain "gov.co".
_TWO_LEVEL_SUFFIXES: frozenset[str] = frozenset(
    {
        "com",
        "gov",
        "gob",
        "org",
        "net",
        "edu",
        "co",
        "ac",
        "mil",
        "int",
        "nom",
        "web",
    }
)

_APPLY_SCORE_TEXT = 6
_APPLY_SCORE_TITLE = 4
_APPLY_SCORE_HREF = 3
_APPLY_SCORE_FORM_HOST = 8
_APPLY_SCORE_SAME_DOMAIN = 2
_APPLY_SCORE_OFFSITE_PENALTY = 4
_APPLY_SCORE_THRESHOLD = 5


def _registrable_domain(url: str) -> str:
    """Best-effort registrable domain ("sub.fondo.gov.co" → "fondo.gov.co")."""
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return ""
    labels = [label for label in host.split(".") if label]
    if len(labels) < 3:
        return ".".join(labels)
    if labels[-2] in _TWO_LEVEL_SUFFIXES:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def _matches_apply_keyword(value: str) -> bool:
    normalized = normalize_text(value)
    return any(keyword in normalized for keyword in _APPLY_KEYWORDS)


class _CssNode(Protocol):
    """The selectolax node surface the extractors below rely on.

    Declared as a Protocol because selectolax is imported lazily inside the
    functions; casts to it keep the module-scope import list unchanged.
    """

    attributes: dict[str, str | None]

    def text(
        self,
        deep: bool = True,
        separator: str = "",
        strip: bool = False,
        skip_empty: bool = False,
    ) -> str: ...


class _CssTree(Protocol):
    """A parsed document (or node) that answers CSS selectors."""

    def css(self, selector: str) -> Sequence[_CssNode]: ...


def extract_application_url(html_or_tree: object, base_url: str) -> str | None:
    """Find the most likely "apply here" link on a page.

    Accepts raw HTML (parsed with selectolax) or an already-parsed tree, and
    scores every anchor by its text, ``title`` and ``href``. Well-known form
    hosts and same-registrable-domain links are preferred. Returns an
    absolute URL, or None when no plausible candidate exists.
    """
    if html_or_tree is None or not base_url:
        return None
    try:
        if hasattr(html_or_tree, "css"):
            tree = cast("_CssTree", html_or_tree)
        else:
            if not isinstance(html_or_tree, str) or not html_or_tree.strip():
                return None
            from selectolax.lexbor import LexborHTMLParser as HTMLParser

            tree = cast("_CssTree", HTMLParser(html_or_tree))

        base_domain = _registrable_domain(base_url)
        best_url: str | None = None
        best_score = 0
        for anchor in tree.css("a"):
            href = (anchor.attributes.get("href") or "").strip()
            if not href:
                continue
            lowered_href = href.lower()
            if lowered_href.startswith(_SKIPPED_HREF_SCHEMES):
                continue
            absolute = safe_urljoin(base_url, href)
            if not absolute.lower().startswith(("http://", "https://")):
                continue

            normalized_absolute = normalize_text(absolute)
            is_form_host = any(host in normalized_absolute for host in _FORM_HOSTS)
            score = 0
            if _matches_apply_keyword(anchor.text() or ""):
                score += _APPLY_SCORE_TEXT
            if _matches_apply_keyword(anchor.attributes.get("title") or ""):
                score += _APPLY_SCORE_TITLE
            if _matches_apply_keyword(href):
                score += _APPLY_SCORE_HREF
            if is_form_host:
                score += _APPLY_SCORE_FORM_HOST
            if base_domain and _registrable_domain(absolute) == base_domain:
                score += _APPLY_SCORE_SAME_DOMAIN
            elif not is_form_host:
                score -= _APPLY_SCORE_OFFSITE_PENALTY

            if score > best_score:
                best_score = score
                best_url = absolute
        return best_url if best_score >= _APPLY_SCORE_THRESHOLD else None
    except Exception:
        return None


# ── Consolidated structured data (JSON-LD → microdata → OpenGraph) ────────

_STRUCTURED_KEYS: tuple[str, ...] = (
    "title",
    "summary",
    "open_date",
    "close_date",
    "funding_raw",
    "funding_value",
    "funding_currency",
    "application_url",
    "categories",
    "eligible_applicants",
)

_STRUCTURED_TITLE_KEYS = ("name", "title", "headline")
_STRUCTURED_SUMMARY_KEYS = ("description", "summary", "abstract")
_STRUCTURED_OPEN_KEYS = ("startdate", "validfrom", "opendate", "start_date")
_STRUCTURED_CLOSE_KEYS = (
    "enddate",
    "closedate",
    "deadline",
    "validthrough",
    "close_date",
    "applicationdeadline",
)
_STRUCTURED_FUNDING_KEYS = ("funding", "fundingamount", "amount")
_STRUCTURED_URL_KEYS = ("url", "applicationurl")
_STRUCTURED_CATEGORY_KEYS = ("keywords", "about", "category")
_STRUCTURED_AUDIENCE_KEYS = ("eligibleapplicant", "eligibleapplicants", "audience")

_STRUCTURED_LIST_SPLIT = re.compile(r"[,;|]")
_STRUCTURED_URL_ATTR_TAGS = frozenset({"a", "link", "area", "img", "source"})


def _structured_skeleton() -> dict[str, object]:
    # Key by key rather than dict.fromkeys(): that one returns dict[str, None],
    # which is not assignable to the object-valued mapping the callers share.
    result: dict[str, object] = {}
    for key in _STRUCTURED_KEYS:
        result[key] = None
    result["categories"] = []
    result["eligible_applicants"] = []
    return result


def _as_text_list(value: object) -> list[str]:
    """Flatten a schema.org string / list / node value into a list of strings."""
    collected: list[str] = []
    if isinstance(value, str):
        collected.extend(part.strip() for part in _STRUCTURED_LIST_SPLIT.split(value))
    elif isinstance(value, dict):
        name = value.get("name") or value.get("title")
        if isinstance(name, str):
            collected.append(name.strip())
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            collected.extend(_as_text_list(item))
    elif value is not None and not isinstance(value, bool):
        collected.append(str(value).strip())
    unique: list[str] = []
    seen: set[str] = set()
    for item in collected:
        if item and item not in seen:
            seen.add(item)
            unique.append(item)
    return unique


def _parse_structured_date(value: object, *, is_open: bool) -> datetime | None:
    if value is None:
        return None
    text = clean_text(str(value))
    if not text:
        return None
    parsed = parse_date_text(text)
    if parsed:
        return parsed
    return extract_open_date(text) if is_open else extract_close_date(text)


def _to_float(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        return _funding_number_to_float(value.strip())
    return None


def _assign_structured_funding(result: dict[str, object], value: object) -> None:
    """Fill the funding_* keys from a JSON-LD/microdata funding value."""
    if result["funding_raw"] is not None or result["funding_value"] is not None:
        return
    if isinstance(value, dict):
        lowered = {str(key).lower(): item for key, item in value.items()}
        nested = (
            lowered.get("value")
            if lowered.get("value") is not None
            else lowered.get("amount")
            if lowered.get("amount") is not None
            else lowered.get("maxvalue")
        )
        if isinstance(nested, dict):
            _assign_structured_funding(result, nested)
            return
        currency = (
            lowered.get("currency") or lowered.get("currencycode") or lowered.get("pricecurrency")
        )
        numeric = _to_float(nested)
        if numeric is not None:
            iso = str(currency).strip().upper()[:3] if currency else None
            result["funding_value"] = numeric
            result["funding_currency"] = iso or None
            result["funding_raw"] = f"{nested} {iso}".strip() if iso else str(nested)
        return
    text = clean_text(str(value)) if value is not None else ""
    if not text:
        return
    raw, numeric, currency = extract_funding_details(text)
    result["funding_raw"] = raw or text[:200]
    result["funding_value"] = numeric
    result["funding_currency"] = currency


def _iter_jsonld_items(payload: object):
    """Yield every mapping in a JSON-LD payload, descending into @graph."""
    if isinstance(payload, dict):
        graph = payload.get("@graph")
        if isinstance(graph, (list, tuple)):
            for item in graph:
                yield from _iter_jsonld_items(item)
        yield payload
    elif isinstance(payload, (list, tuple)):
        for item in payload:
            yield from _iter_jsonld_items(item)


def _first_value(item: dict[str, object], keys: tuple[str, ...]) -> object:
    lowered = {str(key).lower(): value for key, value in item.items()}
    for key in keys:
        value = lowered.get(key)
        if value not in (None, "", [], {}):
            return value
    return None


def _apply_structured_item(
    result: dict[str, object], item: dict[str, object], base_url: str | None
) -> None:
    """Merge one property mapping into ``result``, never overwriting a hit."""
    if result["title"] is None:
        title = _first_value(item, _STRUCTURED_TITLE_KEYS)
        if isinstance(title, str) and clean_text(title):
            result["title"] = clean_text(title)
    if result["summary"] is None:
        summary = _first_value(item, _STRUCTURED_SUMMARY_KEYS)
        if isinstance(summary, str) and clean_text(summary):
            result["summary"] = clean_text(summary)
    if result["open_date"] is None:
        result["open_date"] = _parse_structured_date(
            _first_value(item, _STRUCTURED_OPEN_KEYS), is_open=True
        )
    if result["close_date"] is None:
        result["close_date"] = _parse_structured_date(
            _first_value(item, _STRUCTURED_CLOSE_KEYS), is_open=False
        )
    _assign_structured_funding(result, _first_value(item, _STRUCTURED_FUNDING_KEYS))
    if result["application_url"] is None:
        url_value = _first_value(item, _STRUCTURED_URL_KEYS)
        if isinstance(url_value, dict):
            url_value = url_value.get("url")
        if isinstance(url_value, str) and url_value.strip():
            candidate = url_value.strip()
            absolute = safe_urljoin(base_url, candidate) if base_url else candidate
            if absolute.lower().startswith(("http://", "https://")):
                result["application_url"] = absolute
    if not result["categories"]:
        result["categories"] = _as_text_list(_first_value(item, _STRUCTURED_CATEGORY_KEYS))
    if not result["eligible_applicants"]:
        result["eligible_applicants"] = _as_text_list(_first_value(item, _STRUCTURED_AUDIENCE_KEYS))


def extract_structured_data(html: str, base_url: str | None = None) -> dict[str, object]:
    """Read JSON-LD, microdata and OpenGraph into one normalized dict.

    Priority is JSON-LD → microdata → OpenGraph/meta: a value found by an
    earlier source is never overwritten by a later one. Malformed JSON-LD is
    skipped silently. Always returns every key in ``_STRUCTURED_KEYS``.
    """
    result = _structured_skeleton()
    if not html or not isinstance(html, str):
        return result
    try:
        import json as _json

        from selectolax.lexbor import LexborHTMLParser as HTMLParser

        tree = HTMLParser(html)

        for script in tree.css("script[type='application/ld+json']"):
            try:
                payload = _json.loads(script.text() or "")
            except Exception:
                continue
            for item in _iter_jsonld_items(payload):
                _apply_structured_item(result, item, base_url)

        microdata: dict[str, object] = {}
        for node in tree.css("[itemprop]"):
            prop = (node.attributes.get("itemprop") or "").strip().lower()
            if not prop or prop in microdata:
                continue
            value = node.attributes.get("content")
            if value is None and node.tag in _STRUCTURED_URL_ATTR_TAGS:
                value = node.attributes.get("href") or node.attributes.get("src")
            if value is None:
                value = node.text()
            value = clean_text(value)
            if value:
                microdata[prop] = value
        if microdata:
            _apply_structured_item(result, microdata, base_url)

        if result["title"] is None:
            node = cast("_CssNode", tree.css_first("meta[property='og:title']"))
            title = clean_text(node.attributes.get("content") if node else None)
            if title:
                result["title"] = title
        if result["summary"] is None:
            for selector in ("meta[property='og:description']", "meta[name='description']"):
                node = cast("_CssNode", tree.css_first(selector))
                summary = clean_text(node.attributes.get("content") if node else None)
                if summary:
                    result["summary"] = summary
                    break
        if result["application_url"] is None and base_url:
            result["application_url"] = extract_application_url(tree, base_url)
    except Exception:
        return result
    return result


_RAW_TEXT_LIMIT = 15000
_SUMMARY_LIMIT = 1200
_DESCRIPTION_LIMIT = 4000

_NARRATIVE_EXTRACTORS: tuple[tuple[str, Callable[[str], list[str]]], ...] = (
    ("eligible_applicants", extract_eligibility),
    ("requirements", extract_requirements),
    ("documents_required", extract_documents_required),
    ("evaluation_criteria", extract_evaluation_criteria),
    ("restrictions", extract_restrictions),
)


def _node_visible_text(node: object) -> str:
    if node is None:
        return ""
    element = cast("_CssNode", node)
    try:
        return (element.text(separator="\n") or "").strip()
    except TypeError:
        return ((element.text() if hasattr(node, "text") else "") or "").strip()


def _prefer_longer_text(current: str | None, incoming: str | None) -> str:
    left = (current or "").strip()
    right = (incoming or "").strip()
    if not right:
        return left
    if not left:
        return right
    return right if len(right) > len(left) else left


def extract_page_fields(
    *,
    html: str | None = None,
    text: str | None = None,
    page_url: str | None = None,
) -> dict[str, object]:
    """Pull every opportunity field we can read from a page.

    Combines JSON-LD/microdata/OpenGraph with the labelled-section, date and
    funding extractors. Missing values are ``None`` or ``[]`` — never inferred
    from another field. Safe on empty or malformed input.
    """
    result: dict[str, object] = {
        "title": None,
        "summary": None,
        "description": None,
        "open_date": None,
        "close_date": None,
        "funding_amount_raw": None,
        "funding_amount_value": None,
        "funding_amount_currency": None,
        "application_url": None,
        "categories": [],
        "eligible_applicants": [],
        "requirements": [],
        "documents_required": [],
        "evaluation_criteria": [],
        "restrictions": [],
        "raw_text": None,
    }
    page_text = text or ""
    if html and isinstance(html, str):
        structured = extract_structured_data(html, page_url)
        if structured.get("title"):
            result["title"] = structured["title"]
        if structured.get("summary"):
            result["summary"] = structured["summary"]
        if structured.get("open_date") is not None:
            result["open_date"] = structured["open_date"]
        if structured.get("close_date") is not None:
            result["close_date"] = structured["close_date"]
        if structured.get("funding_raw"):
            result["funding_amount_raw"] = structured["funding_raw"]
        if structured.get("funding_value") is not None:
            result["funding_amount_value"] = structured["funding_value"]
        if structured.get("funding_currency"):
            result["funding_amount_currency"] = structured["funding_currency"]
        if structured.get("application_url"):
            result["application_url"] = structured["application_url"]
        if structured.get("categories"):
            result["categories"] = list(cast("list[str]", structured["categories"] or []))
        if structured.get("eligible_applicants"):
            result["eligible_applicants"] = list(
                cast("list[str]", structured["eligible_applicants"] or [])
            )
        try:
            from selectolax.lexbor import LexborHTMLParser as HTMLParser

            tree = HTMLParser(html)
            if result["title"] is None:
                heading = tree.css_first("h1")
                heading_text = clean_text(_node_visible_text(heading)) if heading else ""
                if heading_text:
                    result["title"] = heading_text[:180]
            for selector in ("article", "main", "[role='main']", ".content", "#content", "body"):
                node = tree.css_first(selector)
                extracted = _node_visible_text(node)
                if len(extracted) > len(page_text):
                    page_text = extracted
        except Exception:
            if not page_text:
                page_text = html

    # E19 targeted detail parsers (host-gated): higher precision than the
    # generic sweep for fichas with known structure, gap-fill only — a slot
    # already filled above (JSON-LD/microdata) is never overwritten, and
    # non-matching hosts skip this entirely.
    if html and isinstance(html, str) and page_url:
        try:
            host = (urlparse(page_url).hostname or "").lower()
        except ValueError:
            host = ""
        targeted: dict[str, object] | None = None
        if _NOVO_HOST_MARKER in host:
            try:
                from app.connectors.wordpress_grants import extract_novo_detail_fields

                targeted = extract_novo_detail_fields(html)
            except Exception:
                targeted = None
        elif _FONDO_HOST_MARKER in host:
            targeted = extract_fondo_detail_fields(html)
        elif _UNITAR_HOST_MARKER in host:
            targeted = extract_unitar_detail_fields(html)
        if targeted:
            for key in (
                "open_date",
                "close_date",
                "funding_amount_raw",
                "funding_amount_value",
                "funding_amount_currency",
            ):
                if result[key] is None and targeted.get(key) is not None:
                    result[key] = targeted[key]

    if page_text:
        if result["open_date"] is None:
            result["open_date"] = extract_open_date(page_text)
        if result["close_date"] is None:
            result["close_date"] = extract_close_date(page_text)
        raw, value, currency = extract_funding_details(page_text)
        if result["funding_amount_raw"] is None:
            raw = raw or extract_funding_amount(page_text)
        if result["funding_amount_raw"] is None and raw:
            result["funding_amount_raw"] = raw
        if result["funding_amount_value"] is None and value is not None:
            result["funding_amount_value"] = value
        if result["funding_amount_currency"] is None and currency:
            result["funding_amount_currency"] = currency
        for key, extractor in _NARRATIVE_EXTRACTORS:
            if result[key]:
                continue
            try:
                items = list(extractor(page_text) or [])
            except Exception:
                items = []
            if items:
                result[key] = items
        if result["summary"] is None:
            collapsed = clean_text(page_text)
            if collapsed and not looks_like_noise_text(collapsed):
                result["summary"] = collapsed[:_SUMMARY_LIMIT]
        if result["description"] is None:
            collapsed = clean_text(page_text)
            if collapsed:
                result["description"] = collapsed[:_DESCRIPTION_LIMIT]
        result["raw_text"] = page_text[:_RAW_TEXT_LIMIT]

    if result["application_url"] is None and html and page_url:
        result["application_url"] = extract_application_url(html, page_url)
    return result


def apply_extracted_fields(
    candidate: OpportunityCandidate,
    extracted: dict[str, object],
    *,
    prefer_extracted_text: bool = False,
) -> OpportunityCandidate:
    """Copy extracted fields onto ``candidate``, filling gaps only by default.

    When ``prefer_extracted_text`` is true (detail-page merge), a longer
    incoming title/summary/description/raw_text replaces the list-card snippet.
    Existing non-empty dates, funding and narrative lists are never overwritten.
    """
    from dataclasses import replace

    updates: dict[str, object] = {}

    extra_title = extracted.get("title")
    if isinstance(extra_title, str) and extra_title.strip():
        if not candidate.title or (
            prefer_extracted_text and len(extra_title) > len(candidate.title)
        ):
            updates["title"] = extra_title.strip()[:180]

    for text_key in ("summary", "description", "raw_text"):
        incoming = extracted.get(text_key)
        if not isinstance(incoming, str) or not incoming.strip():
            continue
        current = getattr(candidate, text_key) or ""
        if current and not prefer_extracted_text:
            continue
        chosen = (
            _prefer_longer_text(current, incoming) if prefer_extracted_text else incoming.strip()
        )
        if chosen and chosen != current:
            limit = (
                _RAW_TEXT_LIMIT
                if text_key == "raw_text"
                else (_DESCRIPTION_LIMIT if text_key == "description" else _SUMMARY_LIMIT)
            )
            updates[text_key] = chosen[:limit]

    for key in (
        "open_date",
        "close_date",
        "funding_amount_raw",
        "funding_amount_value",
        "funding_amount_currency",
        "application_url",
        "region",
        "external_id",
    ):
        if getattr(candidate, key, None) not in (None, ""):
            continue
        value = extracted.get(key)
        if value not in (None, ""):
            updates[key] = value

    for key in (
        "eligible_applicants",
        "requirements",
        "documents_required",
        "evaluation_criteria",
        "restrictions",
        "categories",
        "topics",
    ):
        current = getattr(candidate, key, None) or []
        incoming = cast("list[str]", extracted.get(key) or [])
        if not current and incoming:
            updates[key] = list(incoming)

    return replace(candidate, **updates) if updates else candidate


_SNIPPET_MAX_LEN = 50_000
_SNIPPET_DOC_MARKERS = ("<html", "<body", "<!doctype")
_SNIPPET_CARD_SELECTOR = "article, .card, .views-row"


def is_safe_candidate_snippet(html: str | None, official_url: str | None = None) -> bool:
    """Return True when ``html`` is a candidate-scoped fragment safe for structured fill.

    Rejects empty/oversized input, full documents, and multi-card list shells.
    RSS/API description HTML and World Bank notice fragments pass when they
    satisfy those checks. ``official_url`` is accepted for callers that want
    path affinity but is not required for text-only description snippets.
    """
    if not html or not isinstance(html, str):
        return False
    if len(html) > _SNIPPET_MAX_LEN:
        return False
    lowered = html.lower()
    if any(marker in lowered for marker in _SNIPPET_DOC_MARKERS):
        return False
    try:
        from urllib.parse import urlparse

        from selectolax.lexbor import LexborHTMLParser as HTMLParser

        tree = HTMLParser(html)
        card_nodes = tree.css(_SNIPPET_CARD_SELECTOR)
        # Union selectors can match the same element twice (e.g. article.card).
        unique_cards = {node.html for node in card_nodes if getattr(node, "html", None)}
        if len(unique_cards) > 1:
            return False
        distinct_paths: set[str] = set()
        for anchor in tree.css("a[href]"):
            href = (anchor.attributes.get("href") or "").strip()
            if not href.startswith(("http://", "https://")):
                continue
            path = urlparse(href).path.rstrip("/") or "/"
            distinct_paths.add(path)
            if len(distinct_paths) > 3:
                return False
    except Exception:
        return False
    # official_url reserved for affinity checks by callers; fragments without
    # matching links (RSS/WB notice text) remain eligible after shell checks.
    _ = official_url
    return True


def fill_candidate_from_content(
    candidate: OpportunityCandidate,
    *,
    html: str | None = None,
    text: str | None = None,
    page_url: str | None = None,
) -> OpportunityCandidate:
    """Fill missing candidate fields from page HTML and/or visible text."""
    extracted = extract_page_fields(
        html=html, text=text, page_url=page_url or candidate.official_url
    )
    return apply_extracted_fields(candidate, extracted)


def thin_fill_candidate(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Post-construct text-only fill for specialized connectors (never list html=)."""
    text = candidate.raw_text or candidate.summary or None
    return fill_candidate_from_content(
        candidate,
        text=text,
        page_url=candidate.official_url,
    )


def thin_fill_candidates(candidates: list[OpportunityCandidate]) -> list[OpportunityCandidate]:
    """Apply :func:`thin_fill_candidate` to each item in a parse result list."""
    return [thin_fill_candidate(candidate) for candidate in candidates]


def unique_links(links: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for link in links:
        normalized = clean_text(link)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        result.append(normalized)
    return result


FETCH_TIMEOUT_CAP = 120  # Hard cap per request (seconds), even if config says higher


# ── User-Agent rotation pool ────────────────────────────────────────────────

_UA_POOL: list[str] = [
    # Chrome 125+ (Windows)
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    # Chrome 125+ (macOS)
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    # Firefox 127 (Windows)
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:127.0) Gecko/20100101 Firefox/127.0",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:128.0) Gecko/20100101 Firefox/128.0",
    # Firefox 127 (macOS)
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14.5; rv:127.0) Gecko/20100101 Firefox/127.0",
    # Edge 125 (Windows)
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36 Edg/125.0.0.0",
    # Safari 17.5 (macOS)
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Safari/605.1.15",
    # Chrome 125 (Linux)
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    # Mobile Chrome (Android)
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Mobile Safari/537.36",
]


def _random_user_agent() -> str:
    """Return a random User-Agent from the pool."""
    import random as _random

    return _random.choice(_UA_POOL)


def _resolve_proxy() -> str | None:
    """Pick a random proxy from the configured list, or None."""
    from app.core.config import get_settings as _settings

    proxies = _settings().scraping_proxy_list
    if not proxies:
        return None
    import random as _random

    return _random.choice(proxies)


# ── Date parsing constants ────────────────────────────────────────────────
_SPANISH_MONTHS: dict[str, int] = {
    "enero": 1,
    "febrero": 2,
    "marzo": 3,
    "abril": 4,
    "mayo": 5,
    "junio": 6,
    "julio": 7,
    "agosto": 8,
    "septiembre": 9,
    "setiembre": 9,
    "octubre": 10,
    "noviembre": 11,
    "diciembre": 12,
}

_ISO_DATE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_SLASH_DATE = re.compile(r"\b(\d{1,2}/\d{1,2}/\d{4})\b")
_ENGLISH_DATE = re.compile(r"\b([A-Za-z]{3,9})\s+(\d{1,2}),\s+(\d{4})\b")
_SPANISH_DATE_COMMA = re.compile(
    r"\b([A-Za-záéíóúñ]+)\s+(\d{1,2}),\s+(\d{4})\b", flags=re.IGNORECASE
)
_SPANISH_DATE_DE = re.compile(
    r"\b(\d{1,2})\s+de\s+([A-Za-záéíóúñ]+)\s+de\s+(\d{4})\b", flags=re.IGNORECASE
)
# Spanish day-month-year where the "de" connector is optional in both slots:
# "30 abril 2026", "30 de abril 2026", "30 abril de 2026", "30 de abril de 2026".
_SPANISH_DATE_FLEX = re.compile(
    r"\b(\d{1,2})\s+(?:de\s+)?([A-Za-záéíóúñ]+),?\s+(?:de\s+)?(\d{4})\b", flags=re.IGNORECASE
)
# Dash-separated numeric dates are read as DMY, consistent with DATE_ORDER=DMY.
_DASH_DATE = re.compile(r"\b(\d{1,2}-\d{1,2}-\d{4})\b")

# Shared alternation of every date shape the tier patterns accept. ISO comes
# first so a full ISO date is never partially consumed by the numeric branch.
# The Spanish branch accepts the contracted article too (`16 junio del 2026`),
# which is how the MinCultura card renders its deadline
# (`Fecha de cierre: 16 junio del 2026 11:59 p. m.`); without it the label walk
# found no date at all (auditoría de fechas, ronda 2 2026-11-18).
_DATE_VALUE_ALT = (
    r"\d{4}-\d{2}-\d{2}"
    r"|\d{1,2}[/-]\d{1,2}[/-]\d{4}"
    r"|\d{1,2}\s+(?:de\s+)?[a-záéíóúñç]+,?\s+(?:de\s+|del\s+)?\d{4}"
    r"|[a-záéíóúñç]+\s+\d{1,2},?\s+\d{4}"
)

# Tier-1 labelled open-date patterns (Spanish, English, Portuguese).
_OPEN_DATE_LABELS: tuple[str, ...] = (
    r"fecha\s+(?:de\s+)?apertura",
    r"apertura\s+(?:de\s+la\s+)?(?:convocatoria|postulaciones)",
    r"apertura",
    r"inicio\s+(?:de\s+(?:la\s+)?)?(?:convocatoria|postulaciones|inscripciones|recepcion|recepción)",
    r"fecha\s+de\s+inicio",
    r"inicio",
    r"abre\s+(?:el\s+)?(?:dia\s+|día\s+)?",
    r"desde\s+(?:el\s+)?(?:dia\s+|día\s+)?",
    r"disponible\s+a\s+partir\s+de(?:l)?",
    r"a\s+partir\s+de(?:l)?",
    r"opening\s+date",
    r"publication\s+date",
    r"start\s+date",
    r"opens(?:\s+on)?",
    r"data\s+(?:de\s+)?abertura",
    r"inscri[cç][oõ]es\s+a\s+partir\s+de",
)

_OPEN_DATE_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(rf"(?:{label})\s*[:\-]?\s*({_DATE_VALUE_ALT})", flags=re.IGNORECASE)
    for label in _OPEN_DATE_LABELS
)

# ── Labelled close dates inside a listing card ─────────────────────────────
#
# Some listings print the deadline as a labelled field of the *card* (a sibling
# of the title link), not inside the title text: `<span>Cierre: <em>23 Oct
# 2026</em></span>`, `<li>Inscrições: 26/10/2026 a 08/12/2026</li>`,
# `<div class="field">Deadline November 19, 2026 - 13:00 CET</div>`. Those
# dates are in the listing markup, but a parser that only reads the title link
# (or the heading) never sees them.
#
# These helpers read the date that follows a *declared* label. A label that
# opens a date range (`X a Y`, `de X até Y`, `X - Y`) resolves to the *last*
# date of the run: that is the authoritative deadline, including a retified one
# written after the struck-through original. No label with a parseable date →
# ``None``; the helpers never fall back to an unlabelled date, so a publication
# or result date in the same card cannot be mistaken for the deadline.

DEFAULT_CLOSE_DATE_LABELS: tuple[str, ...] = (
    # Spanish
    "fecha de cierre",
    "fecha límite",
    "fecha limite",
    "plazo máximo",
    "plazo maximo",
    "cierre",
    # English
    "application deadline",
    "submission deadline",
    "closing date",
    "deadline",
    "closes",
    # Portuguese
    "submissão de propostas",
    "data de encerramento",
    "encerramento",
    "prazo final",
    "data limite",
    "data final",
    "inscrições",
    "inscricoes",
    "inscrição",
    "inscripciones",
    "inscripción",
)

# Text allowed between two dates of the same run: whitespace, separators and the
# connector words used by the sources in the catalog.
_DATE_RUN_JOINER = re.compile(
    r"[\s,;:/·–—-]*(?:\b(?:a|al|até|ate|ao|hasta|to|bis|and)\b[\s,;:/·–—-]*)?",
    re.IGNORECASE,
)
_DATE_TOKEN_RE = re.compile(_DATE_VALUE_ALT, re.IGNORECASE)
_NO_LABEL_RE = re.compile(r"(?!x)x")


def _label_pattern(labels: Sequence[str] | None) -> re.Pattern[str]:
    """Alternation of *labels*, longest first so one line counts as one hit."""
    ordered = sorted(
        {
            label.strip()
            for label in (labels or DEFAULT_CLOSE_DATE_LABELS)
            if label and label.strip()
        },
        key=len,
        reverse=True,
    )
    if not ordered:
        return _NO_LABEL_RE
    return re.compile("|".join(re.escape(label) for label in ordered), re.IGNORECASE)


def count_close_label_hits(text: str | None, labels: Sequence[str] | None = None) -> int:
    """Count declared close-date labels in *text*.

    A listing container holds one label per card (several across siblings), so
    callers use ``== 1`` to tell a single card from a whole list.
    """
    if not text:
        return 0
    return len(_label_pattern(labels).findall(text))


def _date_run_after(text: str, pos: int) -> str | None:
    """Return the last date of the run that starts at/after *pos*."""
    window = text[pos : pos + 200]
    match = _DATE_TOKEN_RE.search(window)
    if match is None:
        return None
    token = match.group(0)
    end = match.end()
    while True:
        following = _DATE_TOKEN_RE.search(window, end)
        if following is None:
            return token
        if not _DATE_RUN_JOINER.fullmatch(window[end : following.start()]):
            return token
        token = following.group(0)
        end = following.end()


def extract_close_date_from_labels(
    text: str | None,
    labels: Sequence[str] | None = None,
    allow_past: bool = False,
) -> datetime | None:
    """Extract the deadline announced by a declared label in *text*.

    Uses the last date of the label's date run (range end / retified date) and
    returns the latest labelled date when a card repeats the label. Unlabelled
    dates in the same text are ignored. ``None`` when no label carries a
    parseable date.
    """
    if not text:
        return None
    pattern = _label_pattern(labels)
    best: datetime | None = None
    for match in pattern.finditer(text):
        token = _date_run_after(text, match.end())
        if token is None:
            continue
        parsed = _year_guard(parse_date_text(token, allow_past=allow_past), allow_past=allow_past)
        if parsed is not None and (best is None or parsed > best):
            best = parsed
    return best


# Content-Type patterns that indicate JSON responses, even when the
# server sends a different Content-Type header. Some API endpoints
# send text/html or text/plain with JSON body.
_JSON_CONTENT_PATTERNS = (
    "application/json",
    "application/ld+json",
    "application/vnd.api+json",
    "text/json",
)


def _looks_like_json(content: str) -> bool:
    """Quick check if content looks like JSON without full parsing."""
    stripped = content.lstrip()
    return bool(stripped and stripped[0] in "[{")


async def fetch_httpx_text(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    method: str = "GET",
    payload: dict[str, object] | None = None,
    retries: int = 2,
    fallback_content_type: str = "text/html",
    playwright_fallback: bool = True,
    timeout_seconds: int | None = None,
    engine: str = FETCH_ENGINE_HTTPX,
    impersonate: str | None = None,
) -> tuple[str, str, str]:
    from urllib.parse import urlparse

    settings = get_settings()
    request_headers = {"User-Agent": _random_user_agent()}
    if headers:
        request_headers.update(headers)
    parsed_url = urlparse(url)
    if parsed_url.scheme not in {"http", "https"} or _is_private_host(parsed_url.hostname or ""):
        raise ValueError(f"Blocked unsafe URL: {url}")
    request_timeout = min(timeout_seconds or settings.scraping_timeout_seconds, FETCH_TIMEOUT_CAP)
    if engine not in FETCH_ENGINES:
        engine = FETCH_ENGINE_HTTPX
    request_impersonate = impersonate or DEFAULT_CURL_IMPERSONATE
    if not _engine_available(engine):
        logger.warning(
            "fetch_engine_unavailable_falling_back",
            url=url,
            engine=engine,
            fallback=FETCH_ENGINE_HTTPX,
        )
        engine = FETCH_ENGINE_HTTPX

    # Per-domain budget check + burst accounting (023 S3)
    _budget = _get_budget()
    _delay = _budget.delay_for(url)
    if _delay > 0:
        import asyncio as _asyncio

        await _asyncio.sleep(_delay)
    _budget_acquired = _budget.acquire(url)
    if not _budget_acquired:
        raise RuntimeError(f"Domain budget exhausted for {url}")
    # burst window accounting — count toward throttle_max_per_day 150
    try:
        _budget.record_request(url)
    except Exception:
        pass

    try:
        last_error: Exception | None = None
        last_status: int | None = None
        for attempt in range(max(retries, 1)):
            try:
                proxy = _resolve_proxy()
                if engine == FETCH_ENGINE_CURL_CFFI:
                    final_url, body_text, raw_ct = await _curl_cffi_request(
                        url,
                        method=method,
                        payload=payload,
                        headers=request_headers,
                        timeout=request_timeout,
                        proxy=proxy,
                        impersonate=request_impersonate,
                    )
                    if _is_private_host(urlparse(final_url).hostname or ""):
                        raise ValueError(f"Blocked redirect to unsafe URL: {final_url}")
                    return _normalize_body(final_url, body_text, raw_ct, fallback_content_type)
                if proxy:
                    import httpx as _httpx

                    client = _httpx.AsyncClient(proxies=proxy, timeout=request_timeout)
                else:
                    client = await http_client()
                response = await client.request(
                    method,
                    url,
                    json=payload,
                    timeout=request_timeout,
                    headers=request_headers,
                    follow_redirects=True,
                )
                if _is_private_host(urlparse(str(response.url)).hostname or ""):
                    raise ValueError(f"Blocked redirect to unsafe URL: {response.url}")
                last_status = response.status_code
                response.raise_for_status()
                return _normalize_body(
                    str(response.url),
                    response.text,
                    response.headers.get("content-type"),
                    fallback_content_type,
                )
            except httpx.TimeoutException as exc:
                last_error = exc
                if attempt + 1 >= retries:
                    raise RuntimeError(
                        f"Timeout fetching {url} after {request_timeout}s (attempt {attempt + 1}/{retries})"
                    ) from exc
            except httpx.HTTPStatusError as exc:
                last_error = exc
                last_status = exc.response.status_code
                # 429 backoff via DomainBudgetManager
                if exc.response.status_code == 429:
                    try:
                        from app.scraper.domain_budget import get_domain_budget

                        retry_after = exc.response.headers.get("Retry-After")
                        get_domain_budget().handle_429(url, retry_after)
                    except Exception:
                        pass
                # 403 JSON API: don't Playwright-fallback (wastes browser)
                ct = exc.response.headers.get("content-type", "")
                if exc.response.status_code == 403 and "json" in ct.lower():
                    raise
                if attempt + 1 >= retries:
                    break
            except Exception as exc:
                last_error = exc
                if attempt + 1 >= retries:
                    break
        if not playwright_fallback:
            raise last_error or RuntimeError(f"Failed to fetch {url}")
        # 403 JSON API already raised above; remaining 4xx JSON should not fallback
        if last_status == 403 and last_error is not None:
            try:
                if (
                    "json"
                    in str(
                        getattr(getattr(last_error, "response", None), "headers", {}).get(
                            "content-type", ""
                        )
                    ).lower()
                ):
                    raise last_error
            except Exception:
                pass
        if _is_private_host(parsed_url.hostname or ""):
            raise last_error or ValueError(f"Blocked unsafe URL: {url}")
        return await render_page_html(
            url,
            user_agent=request_headers["User-Agent"],
            timeout_ms=request_timeout * 1000,
        )
    finally:
        if _budget_acquired:
            _budget.release(url)


async def fetch_httpx_bytes(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    method: str = "GET",
    payload: dict[str, object] | None = None,
    retries: int = 2,
    fallback_content_type: str = "application/octet-stream",
) -> tuple[str, bytes, str]:
    from urllib.parse import urlparse

    settings = get_settings()
    request_headers = {"User-Agent": settings.scraping_user_agent}
    if headers:
        request_headers.update(headers)
    parsed_url = urlparse(url)
    if parsed_url.scheme not in {"http", "https"} or _is_private_host(parsed_url.hostname or ""):
        raise ValueError(f"Blocked unsafe URL: {url}")

    # Per-domain budget check
    _budget = _get_budget()
    _delay = _budget.delay_for(url)
    if _delay > 0:
        import asyncio as _asyncio

        await _asyncio.sleep(_delay)
    _budget_acquired = _budget.acquire(url)
    if not _budget_acquired:
        raise RuntimeError(f"Domain budget exhausted for {url}")

    try:
        last_error: Exception | None = None
        for attempt in range(max(retries, 1)):
            try:
                client = await http_client()
                response = await client.request(
                    method,
                    url,
                    json=payload,
                    timeout=settings.scraping_timeout_seconds,
                    headers=request_headers,
                    follow_redirects=True,
                )
                if _is_private_host(urlparse(str(response.url)).hostname or ""):
                    raise ValueError(f"Blocked redirect to unsafe URL: {response.url}")
                response.raise_for_status()
                content_type = response.headers.get("content-type", fallback_content_type)
                return str(response.url), response.content, content_type
            except Exception as exc:  # pragma: no cover - network fallback path
                last_error = exc
                if attempt + 1 >= retries:
                    break
        raise last_error or RuntimeError(f"Failed to fetch {url}")
    finally:
        if _budget_acquired:
            _budget.release(url)


# ── Detail-page enrichment for sitemap-based connectors ────────────────

DETAIL_PAGE_TIMEOUT: int = 15

# E20: overall cap for the sequential detail walk in
# ``enrich_candidates_batch`` (per-URL cap stays DETAIL_PAGE_TIMEOUT + 10
# inside ``enrich_from_detail_page``). The 180s per-source scrape budget
# must still fit listing + parse + persist: 120s bounds the pathological
# half-down host (listing OK, every detail hanging) to partials instead
# of a source timeout; healthy hosts finish ~25 fetches well inside it.
_DETAIL_BATCH_TIMEOUT_S: float = 120.0


async def enrich_from_detail_page(url: str) -> dict | None:
    """Fetch a detail page and extract every opportunity field we can read."""
    try:
        import asyncio as _asyncio

        _, content, _ct = await _asyncio.wait_for(
            fetch_httpx_text(
                url, timeout_seconds=DETAIL_PAGE_TIMEOUT, retries=1, playwright_fallback=True
            ),
            timeout=DETAIL_PAGE_TIMEOUT + 10,
        )
    except Exception:
        return None

    result = extract_page_fields(html=content, page_url=url)
    return result if result.get("title") else None


# ── Title cleanup ───────────────────────────────────────────────────────────


def clean_opportunity_title(title: str | None, max_len: int = 150) -> str:
    """Clean and truncate opportunity titles.

    Removes verbose suffixes common in Brazilian/LatAm portals:
    - ``Instituição: ...``
    - ``Cidade: ...``
    - ``Inscrições até: ...``
    - ``Fecha de cierre: ...``
    """
    if not title:
        return title or ""

    text = title.strip()
    if len(text) <= max_len:
        return text

    # Remove verbose Portuguese/Spanish suffixes
    for sep in (
        "Instituição:",
        "instituição:",
        "Cidade:",
        "cidade:",
        "Inscrições até:",
        "inscrições até:",
        "Inscricoes ate:",
        "Fecha de cierre:",
        "fecha de cierre:",
        "Deadline:",
        "Inscrições:",
        "inscrições:",
        "Instituição:",
        "instituição:",
    ):
        idx = text.find(sep)
        if idx > 20:  # Only if separator is past the first meaningful part
            text = text[:idx].strip()
            break

    # If still too long, smart truncate at last period/semicolon before max_len
    if len(text) > max_len:
        for sep_char in (".", ";", "|", "/"):
            truncated = text[:max_len]
            last_sep = truncated.rfind(sep_char)
            if last_sep > max_len // 2:
                return truncated[:last_sep].strip() + "."
        return text[:max_len].rsplit(" ", 1)[0] + "..."

    return text


# ── Country inference ───────────────────────────────────────────────────────


_COUNTRY_MAP: dict[str, str] = {
    # Domains → country
    "findeter.gov.co": "Colombia",
    "minciencias.gov.co": "Colombia",
    "icetex.gov.co": "Colombia",
    "apccolombia.gov.co": "Colombia",
    "procolombia.co": "Colombia",
    "colfuturo.org": "Colombia",
    "dane.gov.co": "Colombia",
    "sena.edu.co": "Colombia",
    "rutanmedellin.org": "Colombia",
    "ccb.org.co": "Colombia",
    "bancoldex.com": "Colombia",
    "unal.edu.co": "Colombia",
    "udea.edu.co": "Colombia",
    "innpulsacolombia.com": "Colombia",
    "artesaniasdecolombia.com.co": "Colombia",
    "fondoemprender.com": "Colombia",
    "fapesp.br": "Brazil",
    "finep.gov.br": "Brazil",
    "gov.br": "Brazil",
    "anp.gov.br": "Brazil",
    "faperj.br": "Brazil",
    "fapemig.br": "Brazil",
    "conicet.gov.ar": "Argentina",
    "anid.cl": "Chile",
    "conahcyt.mx": "Mexico",
    "gob.pe": "Peru",
    "conacyt.gov.py": "Paraguay",
    "nsf.gov": "United States",
    "grants.gov": "United States",
    "ukri.org": "United Kingdom",
    "wellcome.org": "United Kingdom",
    "ec.europa.eu": "European Union",
    "eufundingportal.eu": "European Union",
    "giz.de": "Germany",
    "dfg.de": "Germany",
    "sida.se": "Sweden",
    "norad.no": "Norway",
    "um.dk": "Denmark",
    "novonordiskfonden.dk": "Denmark",
    "lundbeckfonden.com": "Denmark",
    "veluxfonden.dk": "Denmark",
    "un.org": "International",
    "unesco.org": "International",
    "undp.org": "International",
    "thegef.org": "International",
    "greenclimate.fund": "International",
    "iadb.org": "International",
    "oei.int": "International",
    "cepal.org": "International",
    "segib.org": "International",
    "globalinnovation.fund": "International",
    "fordfoundation.org": "International",
    "rockefellerfoundation.org": "International",
    # Entities → country
    "findeter": "Colombia",
    "minciencias": "Colombia",
    "icetex": "Colombia",
    "apc colombia": "Colombia",
    "procolombia": "Colombia",
    "colfuturo": "Colombia",
    "dane": "Colombia",
    "sena": "Colombia",
    "innpulsa": "Colombia",
    "fondo emprender": "Colombia",
    "universidad nacional": "Colombia",
    "universidad de los andes": "Colombia",
    "uniandes": "Colombia",
    "fapesp": "Brazil",
    "finep": "Brazil",
    "cnpq": "Brazil",
    "capes": "Brazil",
    "conicet": "Argentina",
    "fondecyt": "Chile",
    "conahcyt": "Mexico",
    "concytec": "Peru",
    "bndes": "Brazil",
    "developmentaid": "International",
    "undef": "International",
    "un women": "International",
    "unesco": "International",
    "undp": "International",
    "ukri": "United Kingdom",
    "uk research and innovation": "United Kingdom",
    "wellcome trust": "United Kingdom",
    "wellcome": "United Kingdom",
    "horizon europe": "European Union",
    "eic accelerator": "European Union",
    "giz": "Germany",
    "cdti": "Spain",
    "isciii": "Spain",
    "aecid": "Spain",
}


def infer_country_from_entity(entity_name: str | None, official_url: str | None = None) -> str:
    """Infer country from entity name or domain.

    Returns a country string or "Por validar" if unrecognised.
    """
    # 1. Try domain first (most specific)
    if official_url:
        domain = official_url.lower()
        # Handle bare domains without scheme
        if not domain.startswith("http"):
            domain = "http://" + domain
        from urllib.parse import urlparse

        parsed = urlparse(domain)
        hostname = parsed.hostname or ""
        if hostname.startswith("www."):
            hostname = hostname[4:]
        # Check domain → country map
        for key, country in _COUNTRY_MAP.items():
            if key in hostname:
                return country

    # 2. Try entity name
    if entity_name:
        lower = entity_name.lower().strip()
        for key, country in _COUNTRY_MAP.items():
            if key in lower:
                return country

    return "Por validar"


#: Worst-case wall time one detail fetch can burn: the 15s request cap inside
#: ``enrich_from_detail_page`` plus its 10s slack. A *bounded* walk never
#: starts a fetch with less than this left, so a budget cut degrades to
#: partial enrichment instead of the outer per-source ``wait_for`` killing the
#: whole run (measured: a 90s source spending the flat 120s walk ended with 0
#: items persisted).
_DETAIL_FETCH_START_MARGIN_S: float = DETAIL_PAGE_TIMEOUT + 10.0


def _detail_slot_count(url: str) -> int:
    """Concurrent detail fetches the domain budget grants for *url*'s host.

    Read-only: the walk sizes its own pool to the slots the budget would give,
    so ``fetch_httpx_text`` always finds a free slot and never refuses with
    "Domain budget exhausted" — the denial storm that made this walk serial
    (E20). Falls back to 1 (fully sequential, the old behaviour) when the
    budget cannot be read.
    """
    try:
        from app.scraper.domain_budget import get_domain_budget

        return max(1, int(get_domain_budget().max_concurrent_for(url)))
    except Exception:
        return 1


#: Detail-page extraction cache, keyed by URL.
#:
#: ``enrich_pilot_candidates`` re-selects the same missing fichas on every run
#: (the filter and its window are stable by design), so back-to-back runs
#: refetched byte-identical pages: 5 fetches x ~0.2s of pure waste, and up to
#: 5 x 25s when the host hangs. Only *successful* extractions are stored (a
#: failure must be retried, never cached as empty), the merge stays gap-fill
#: only, and the TTL bounds staleness on a page that changed.
_DETAIL_EXTRACTION_CACHE_TTL_S: float = 1800.0
_DETAIL_EXTRACTION_CACHE_MAX: int = 256
_DETAIL_EXTRACTION_CACHE: dict[str, tuple[float, dict]] = {}


def clear_detail_extraction_cache() -> None:
    """Drop every cached detail extraction (tests and admin resets)."""
    _DETAIL_EXTRACTION_CACHE.clear()


def _cached_detail_extraction(url: str) -> dict | None:
    """Return a fresh cached extraction for *url*, or ``None`` to go fetch."""
    entry = _DETAIL_EXTRACTION_CACHE.get(url)
    if entry is None:
        return None
    stored_at, detail = entry
    if (time.monotonic() - stored_at) > _DETAIL_EXTRACTION_CACHE_TTL_S:
        _DETAIL_EXTRACTION_CACHE.pop(url, None)
        return None
    # Re-insert to keep the dict ordered by recency (LRU eviction below).
    _DETAIL_EXTRACTION_CACHE.pop(url, None)
    _DETAIL_EXTRACTION_CACHE[url] = (stored_at, detail)
    return detail


def _store_detail_extraction(url: str, detail: dict) -> None:
    """Cache a non-empty extraction; a title-less page carries nothing to reuse."""
    if not detail.get("title"):
        return
    while len(_DETAIL_EXTRACTION_CACHE) >= _DETAIL_EXTRACTION_CACHE_MAX:
        _DETAIL_EXTRACTION_CACHE.pop(next(iter(_DETAIL_EXTRACTION_CACHE)), None)
    _DETAIL_EXTRACTION_CACHE[url] = (time.monotonic(), detail)


async def enrich_candidates_batch(
    candidates: list[OpportunityCandidate],
    max_fetches: int | None = None,
    *,
    budget_s: float | None = None,
) -> list[OpportunityCandidate]:
    """Batch-enrich low-confidence candidates by fetching detail pages.

    Fetches up to ``max_fetches`` detail pages, extracts close_date,
    funding_amount, and title, then returns an enriched copy of the full
    candidate list. Order and count are preserved and the merge is gap-fill
    only, so a field that arrived in the listing always wins.

    Concurrency: pages for the same host run in parallel up to that host's
    ``domain_budget`` slot count and never above it. E20 made this walk serial
    because a 25-wide gather starved the per-host budget (1-2 slots) and
    ``fetch_httpx_text`` refused the excess; sizing the pool *from* the budget
    keeps that guarantee and removes the serial cost (measured, 70 pages of
    0.2s: 14.2s serial vs 7.2s with 2 slots/host).

    ``budget_s`` bounds the walk by wall time; ``None`` keeps the historical
    flat ``_DETAIL_BATCH_TIMEOUT_S`` cap and start behaviour. With a bounded
    budget no fetch is started once less than
    ``_DETAIL_FETCH_START_MARGIN_S`` remains.
    """
    from copy import deepcopy

    limit = max_fetches if max_fetches is not None else int(get_settings().extraction_detail_limit)
    queue: list[str] = []
    seen_urls: set[str] = set()
    for candidate in candidates[:limit]:
        url = candidate.official_url
        if not url or url in seen_urls:
            continue
        seen_urls.add(url)
        queue.append(url)

    loop = asyncio.get_running_loop()
    bounded = budget_s is not None
    budget = max(0.0, budget_s) if bounded else _DETAIL_BATCH_TIMEOUT_S
    deadline = loop.time() + budget
    start_margin = _DETAIL_FETCH_START_MARGIN_S if bounded else 0.0
    semaphores: dict[str, asyncio.Semaphore] = {}
    url_to_data: dict[str, dict | None] = {}

    def _semaphore_for(url: str) -> asyncio.Semaphore:
        host = (urlparse(url).hostname or "").lower()
        semaphore = semaphores.get(host)
        if semaphore is None:
            semaphore = asyncio.Semaphore(_detail_slot_count(url))
            semaphores[host] = semaphore
        return semaphore

    async def _one(url: str) -> None:
        async with _semaphore_for(url):
            cached = _cached_detail_extraction(url)
            if cached is not None:
                url_to_data.setdefault(url, cached)
                return
            if deadline - loop.time() <= start_margin:
                return
            try:
                detail = await enrich_from_detail_page(url)
            except Exception:
                detail = None
            if isinstance(detail, dict) and detail.get("title"):
                url_to_data.setdefault(url, detail)
                _store_detail_extraction(url, detail)

    if queue:
        try:
            async with asyncio.timeout(max(0.05, budget)):
                await asyncio.gather(*(_one(url) for url in queue))
        except TimeoutError:
            # Half-down host: keep whatever completed and degrade to partials.
            pass

    enriched: list[OpportunityCandidate] = []
    for c in candidates:
        detail = url_to_data.get(c.official_url)
        if detail:
            merged = apply_extracted_fields(c, detail, prefer_extracted_text=True)
            from dataclasses import replace as _replace

            enriched.append(_replace(merged, confidence_score=0.82))
        else:
            enriched.append(deepcopy(c))
    return enriched


# ── E4 enrichment round 2 (runner-level hook) ───────────────────────────────
#
# Coverage (server, ~3097 opps): open 22%, close 40%, amount 9%. E1 live gains
# were 0; E4 verdict per pilot:
# - ascun-convocatorias DROPPED: the feed returns NEWS posts (/noticias-ies/),
#   not calls, and the live path is WordPressGrantsConnector (factory routes
#   any /wp-json/wp/v2/ base_url there, shadowing AscunConnector) — detail
#   enrichment on news links cannot yield call dates/funding. Replaced by
#   grants-gov: JSON API (search2, explicit openDate/closeDate/award fields),
#   stable detail URLs (search-results-detail/{id}), allowlisted for the SPA
#   retry. Parse caps at 25 rows per fetch.
# - minciencias KEPT GATED (dictamen, no verified fix): degraded with 0 found.
#   Static triage: parse requires /convocatorias/<slug> anchors inside
#   tr/.views-row/article/li containers (plus a link fallback), all gated on
#   TITLE_KEYWORDS in the anchor text. An empty/changed listing (markup moved,
#   Drupal pager ?page=N no longer paging, or JS-rendered cards) yields 0 with
#   no signal to distinguish the cause offline. Guessing selectors without
#   live listing HTML risks breaking the path that works when anchors exist
#   (pinned by test_e4 minciencias triangulation), so no selector change.
# - innpulsa: detail pages are JS shells in SSR (generic title, no
#   dates/funding in served HTML — proven by live probe), so E4 reads
#   open/close/funding from the API payload keys in innpulsa.py
#   (_API_OPEN_DATE_KEYS/_API_CLOSE_DATE_KEYS/_API_FUNDING_KEYS) instead of
#   HTML. The gate stays for the HTML-card fallback path, which carries no
#   dates at all.
# Gating by source key leaves every non-pilot source byte-identical.

# Per-run cap on SSR detail fetches inside ``enrich_pilot_candidates``.
# Server evidence (E25 verification): detail fetches run inside the 90s
# per-source scrape budget, so sources with many missing fichas
# (ascun/cost/sdde) time out with 0 items. Capping the missing window to
# the first 5 candidates per run lets the listing always complete while
# detail coverage progresses run by run (stable order: the missing filter
# below re-selects the same way every run, so skipped fichas are retried
# on later runs). Applies ONLY to the SSR detail fetch — the listing,
# gap-fill merge, and the <=5-candidate path are byte-identical to before.
DETAIL_ENRICHMENT_MAX_FETCHES_PER_RUN: int = 10

DETAIL_ENRICHMENT_PILOT_KEYS: frozenset[str] = frozenset(
    {
        # grants-gov NO: el conector ya publica close_date en el 100% de las
        # filas (search2) y su enriquecimiento de ficha por Playwright costaba
        # ~220 s por corrida (medido 2026-11-23), muy por encima del budget de
        # 180 s. El gap-fill de funding tiene su propio XHR acotado.
        "minciencias",
        "innpulsa",
        "fapesp-brasil",
        "developmentaid-tenders",
        # E14: secihti-mexico-ciencias + universidad-nacional-colombia detail
        # pages are full SSR text with extractable dates and no funding
        # anywhere (DICTAMEN, live-verified) — the existing SSR batch covers
        # them, no connector change.
        "secihti-mexico-ciencias",
        "universidad-nacional-colombia",
        # Habilitadas por medición (2026-11-17): fuentes con más filas sin
        # `close_date` que estaban fuera del piloto (top del ranking medido en
        # producción). Si su ficha tampoco publica la fecha, quedará sin fecha y
        # eso es información, no un fallo. El costo está acotado: ventana de
        # pilotos, caché por URL y corte por presupuesto.
        # Revertidas el 2026-11-17 tras medir 7 fichas reales: unwomen-innovate y
        # anp-brasil ni siquiera tienen filas con URL; faperj (695/857 KB) y
        # lundbeck no publican ningún formato de fecha. El enriquecimiento ahí es
        # costo sin retorno. `findeter-convocatorias` sí muestra ISO + etiqueta
        # pero `extract_close_date` devuelve None: hueco del extractor, se
        # investiga aparte antes de volver a habilitarla.
        "eurimages-council-europe",
        "canada-research-calendar",
        "bogota-cultura-recreacion",
        "secihti-mexico-becas-extranjero",
        "idrd-convocatorias",
        "bogota-desarrollo-economico",
        "inct-brasil",
        # E19: novo-nordisk-grants. The WP JSON list carries ``acf: []``
        # always (no deadline anywhere), but each grant links to a full SSR
        # detail page whose header/sidebar structure is parsed by the
        # host-gated targeted extractor (``extract_novo_detail_fields`` via
        # ``extract_page_fields``) — the existing SSR batch path covers it,
        # no connector fetch change.
        "novo-nordisk-grants",
        # E20: fondo-emprender-sena. The E19 extractor
        # (``extract_fondo_detail_fields`` via ``extract_page_fields``,
        # host-gated on fondoemprender.com) only runs on fetched fichas,
        # and the seed ``detail_enrichment: True`` only drives the
        # connector-level deep fetch (ConfigurableHtmlConnector.parse
        # step 4: confidence < 0.82 filter, first-25 window). The runner
        # gate here COMPLEMENTS it — field-missing filter with its own
        # 25-window, so fichas the connector pass skipped get a second
        # chance. Both merge gap-fill-only; non-pilot sources untouched.
        "fondo-emprender-sena",
        # E22: unitar-courses. The ``event.unitar.org`` ficha carries
        # Deadline/Date-range/Price pairs parsed by the host-gated
        # ``extract_unitar_detail_fields`` via ``extract_page_fields`` —
        # the existing SSR batch path covers it, no connector change.
        "unitar-courses",
        # E25: ascun-convocatorias + cost-open-calls +
        # sdde-bogota-convocatorias. Top unknown-sin-close sources
        # (67/58/48); sdde already gains +4 closes from the listing, so
        # its detail pages may yield even more — the existing SSR batch
        # path covers all three, no connector change.
        # E27: ascun-convocatorias REMOVED again — its feed returns NEWS
        # (/noticias-ies/), detail fetches can never yield call dates and
        # waste the 90s scrape budget (45s fetch + details overflows it).
        # cost-open-calls + sdde-bogota-convocatorias stay in.
        "cost-open-calls",
        "sdde-bogota-convocatorias",
    }
)


def _candidate_needs_detail_enrichment(candidate: OpportunityCandidate) -> bool:
    """True when any E1 target field is still missing (open/close/funding)."""
    return (
        candidate.open_date is None
        or candidate.close_date is None
        or (candidate.funding_amount_raw is None and candidate.funding_amount_value is None)
    )


def _rotating_slice(items: list, limit: int, seed: int) -> list:
    """Return *limit* items starting at a seed-derived offset (wrapping).

    Sources re-emit the same candidates every run; taking the first N forever
    would enrich the same five and never reach the rest. The daily seed makes
    every item get a turn across runs, without adding state.
    """
    total = len(items)
    if limit <= 0 or total == 0:
        return []
    if total <= limit:
        return list(items)
    start = seed % total
    return [items[(start + index) % total] for index in range(limit)]


async def enrich_pilot_candidates(
    source_key: str,
    candidates: list[OpportunityCandidate],
    *,
    budget_s: float | None = None,
    rotation_seed: int | None = None,
) -> list[OpportunityCandidate]:
    """Enrich pilot-source candidates from their detail pages.

    Non-pilot keys and fully-dated/funded candidates pass through untouched
    (no fetch). Otherwise delegates to :func:`enrich_candidates_batch`, which
    reuses the 15s detail timeout and ``extraction_detail_limit`` cap and
    merges via :func:`apply_extracted_fields` (gap-fill only — existing
    dates/funding are never overwritten). Order and count are preserved.

    At most ``DETAIL_ENRICHMENT_MAX_FETCHES_PER_RUN`` missing candidates
    are fetched per run (first in stable order); the rest pass through
    untouched and are retried on later runs. ``budget_s`` is the wall time the
    caller still has for enrichment; it bounds the detail walk so a slow host
    degrades to partial enrichment instead of eating the persist budget.
    """
    if source_key not in DETAIL_ENRICHMENT_PILOT_KEYS:
        return candidates
    missing = [c for c in candidates if _candidate_needs_detail_enrichment(c)]
    if not missing:
        return candidates
    if source_key == "developmentaid-tenders":
        # E11: plain fetch hits a Cloudflare challenge, so the SSR batch
        # path below would burn fetches on junk — go straight to render.
        try:
            return await enrich_developmentaid_render(candidates)
        except Exception:
            return candidates
    seed = rotation_seed if rotation_seed is not None else date.today().toordinal()
    batch = _rotating_slice(missing, DETAIL_ENRICHMENT_MAX_FETCHES_PER_RUN, seed)
    enriched = await enrich_candidates_batch(batch, budget_s=budget_s)
    if not enriched:
        return candidates
    by_url: dict[str, OpportunityCandidate] = {}
    for item in enriched:
        by_url.setdefault(item.official_url, item)
    merged_list = [by_url.get(c.official_url, c) for c in candidates]
    if source_key == "grants-gov":
        # E8: keyless detail XHR fills awards the shell HTML cannot (bounded,
        # best-effort, gap-fill only) before the heavier render+LLM step, so
        # E6 only spends renders on candidates the XHR could not fund.
        try:
            from app.connectors.grants_gov import enrich_grants_gov_funding_xhr

            merged_list = await enrich_grants_gov_funding_xhr(merged_list)
        except Exception:
            pass
        # E6: shells need a bounded render + LLM pass (grants-gov only).
        try:
            return await enrich_grants_gov_render_llm(merged_list)
        except Exception:
            return merged_list
    return merged_list


# ── E6 grants-gov rendered detail + LLM extraction ──────────────────────────
#
# grants-gov detail pages (search-results-detail/{id}) are JS shells in SSR:
# plain-HTML enrichment (batch path above) recovers boilerplate at best, so
# candidates still missing funding get one bounded Playwright render via the
# existing render_page_html helper followed by the existing Gemini structured
# extraction. Best-effort: any render/LLM failure degrades to the candidate
# the batch path produced, never raises. Gap-fill only via
# apply_extracted_fields — existing dates/funding are never overwritten.
# Scoped to grants-gov, pilot-capped at GRANTS_GOV_RENDER_LLM_CAP renders/run.

GRANTS_GOV_RENDER_LLM_CAP: int = 10
GRANTS_GOV_RENDER_TIMEOUT_MS: int = DETAIL_PAGE_TIMEOUT * 1000
GRANTS_GOV_LLM_TEXT_LIMIT: int = 8000


def _candidate_needs_render_llm(candidate: OpportunityCandidate) -> bool:
    """True when a grants-gov candidate still has no funding to gap-fill."""
    return candidate.funding_amount_raw is None and candidate.funding_amount_value is None


def _llm_data_to_candidate_fields(data: dict[str, object]) -> dict[str, object]:
    """Map an LLM extraction payload onto candidate field names.

    Dates arrive as ISO strings and are parsed to datetimes; unparseable or
    absent values are dropped so the gap-fill merge never fabricates fields.
    """
    fields: dict[str, object] = {}
    for key in ("open_date", "close_date"):
        raw = data.get(key)
        if isinstance(raw, str) and raw.strip():
            parsed = parse_date_text(raw.strip())
            if parsed is not None:
                fields[key] = parsed
    raw_amount = data.get("funding_amount_raw")
    if isinstance(raw_amount, str) and raw_amount.strip():
        fields["funding_amount_raw"] = raw_amount.strip()[:200]
    value = data.get("funding_amount_value")
    if value is not None:
        try:
            fields["funding_amount_value"] = float(cast("float | int | str", value))
        except (TypeError, ValueError):
            pass
    currency = data.get("funding_amount_currency")
    if isinstance(currency, str) and currency.strip():
        fields["funding_amount_currency"] = currency.strip().upper()[:3]
    summary = data.get("summary")
    if isinstance(summary, str) and summary.strip():
        fields["summary"] = summary.strip()
    categories = data.get("category", data.get("categories"))
    if isinstance(categories, str):
        categories = [categories]
    if isinstance(categories, (list, tuple)):
        cleaned = [str(item).strip() for item in categories if str(item).strip()][:4]
        if cleaned:
            fields["categories"] = cleaned
    for key in (
        "eligible_applicants",
        "requirements",
        "documents_required",
        "evaluation_criteria",
        "restrictions",
    ):
        items = data.get(key)
        if isinstance(items, (list, tuple)):
            cleaned_items = [str(item).strip() for item in items if str(item).strip()][:12]
            if cleaned_items:
                fields[key] = cleaned_items
    application_url = data.get("application_url")
    if isinstance(application_url, str) and application_url.strip().lower().startswith(
        ("http://", "https://")
    ):
        fields["application_url"] = application_url.strip()
    return fields


async def _enrich_grants_gov_candidate_render_llm(
    candidate: OpportunityCandidate,
) -> dict | None:
    """Render one grants-gov detail page and extract fields via deterministic + LLM.

    Returns an extracted-fields dict ready for apply_extracted_fields, or None
    when the render yields nothing usable. Never raises.
    """
    url = candidate.official_url
    try:
        _, rendered, _ = await render_page_html(
            url,
            wait_until="domcontentloaded",
            timeout_ms=GRANTS_GOV_RENDER_TIMEOUT_MS,
            post_wait_ms=800,
        )
    except Exception:
        return None
    if not rendered or not clean_text(rendered):
        return None
    deterministic = extract_page_fields(html=rendered, page_url=url)
    visible = str(deterministic.get("raw_text") or "") or clean_text(rendered)
    visible = visible.strip()
    if not visible:
        return deterministic if deterministic.get("title") else None
    try:
        from app.core import ai as _ai

        extraction = await _ai.extract_opportunity_structured(visible[:GRANTS_GOV_LLM_TEXT_LIMIT])
    except Exception:
        return deterministic if deterministic.get("title") else None
    try:
        data = extraction.data if extraction is not None else None
    except Exception:
        data = None
    if not isinstance(data, dict) or not data:
        return deterministic if deterministic.get("title") else None
    merged = dict(deterministic)
    for key, value in _llm_data_to_candidate_fields(data).items():
        if merged.get(key) in (None, "", []) and value not in (None, "", []):
            merged[key] = value
    if not merged.get("raw_text") and visible:
        merged["raw_text"] = visible[:_RAW_TEXT_LIMIT]
    return merged if merged.get("title") else None


async def enrich_grants_gov_render_llm(
    candidates: list[OpportunityCandidate],
) -> list[OpportunityCandidate]:
    """Gap-fill unfunded grants-gov candidates via rendered detail + LLM.

    Renders at most GRANTS_GOV_RENDER_LLM_CAP detail pages (funded candidates
    are skipped, order and count are preserved) and merges each result with
    apply_extracted_fields (gap-fill only). Best-effort: never raises.
    """
    try:
        import asyncio
        from copy import deepcopy

        targets = [c for c in candidates if _candidate_needs_render_llm(c)][
            :GRANTS_GOV_RENDER_LLM_CAP
        ]
        if not targets:
            return list(candidates)
        results = await asyncio.gather(
            *(_enrich_grants_gov_candidate_render_llm(c) for c in targets),
            return_exceptions=True,
        )
        url_to_fields: dict[str, dict] = {}
        for candidate, result in zip(targets, results):
            if isinstance(result, dict) and result.get("title"):
                url_to_fields.setdefault(candidate.official_url, result)
        enriched: list[OpportunityCandidate] = []
        for candidate in candidates:
            fields = url_to_fields.get(candidate.official_url)
            if fields is not None:
                enriched.append(
                    apply_extracted_fields(candidate, fields, prefer_extracted_text=True)
                )
            else:
                enriched.append(deepcopy(candidate))
        return enriched
    except Exception:
        return list(candidates)


# ── E11 enrichment batch 3 (runner-level hook) ─────────────────────────────
#
# - fapesp-brasil: NO dedicated connector file (generic HTML path). Detail
#   pages are full SSR text and the deterministic extractors already yield
#   open/close dates from it (live-verified), so the key just joins
#   DETAIL_ENRICHMENT_PILOT_KEYS and the existing SSR batch path covers it.
#   E19: the 77 open rows are bolsas whose ficha states a MONTHLY stipend
#   ("Valor da bolsa: R$ 12.570,00" / "Value: R$ 12.570,00" → 12570.0 BRL
#   via the PT bolsa pattern). The batch gap-fills that figure as-is, never
#   annualized — duration is unknown, so scaling would fabricate.
# - developmentaid-tenders: plain fetch hits a Cloudflare challenge
#   ("Just a moment"), but a bounded Chromium render passes it
#   (live-verified), so it gets a key-gated render-based detail step below
#   (render_page_html + extract_page_fields + apply_extracted_fields,
#   capped, best-effort never-raises, gap-fill only). The SSR batch path is
#   skipped for this key — it would burn fetches on challenge junk.
# - cost-open-calls: DICTAMEN, no code. Its stored rows point at site-nav
#   junk URLs (am-i-eligible, vacancies, multimedia) — a parse-quality
#   problem in the WordPress-API listing path, outside enrichment scope. A
#   future fix belongs in the cost_open_calls parse/validate layer (filter
#   non-call links), not in detail enrichment: enriching junk URLs cannot
#   yield call dates/funding.

DEVELOPMENTAID_RENDER_CAP: int = 5
DEVELOPMENTAID_RENDER_TIMEOUT_MS: int = DETAIL_PAGE_TIMEOUT * 1000

# Markers of a Cloudflare challenge remnant: both must be present (normalized)
# before a render is discarded, so legit pages mentioning either word survive.
_CHALLENGE_MARKERS: tuple[str, ...] = ("just a moment", "cloudflare")


async def _enrich_developmentaid_candidate_render(
    candidate: OpportunityCandidate,
) -> dict | None:
    """Render one developmentaid detail page and extract fields deterministically.

    Returns an extracted-fields dict ready for apply_extracted_fields, or None
    when the render yields nothing usable (including a Cloudflare challenge
    remnant). Never raises.
    """
    url = candidate.official_url
    try:
        _, rendered, _ = await render_page_html(
            url,
            wait_until="domcontentloaded",
            timeout_ms=DEVELOPMENTAID_RENDER_TIMEOUT_MS,
            post_wait_ms=800,
        )
    except Exception:
        return None
    if not rendered or not clean_text(rendered):
        return None
    if all(marker in normalize_text(rendered) for marker in _CHALLENGE_MARKERS):
        return None
    deterministic = extract_page_fields(html=rendered, page_url=url)
    return deterministic if deterministic.get("title") else None


async def enrich_developmentaid_render(
    candidates: list[OpportunityCandidate],
) -> list[OpportunityCandidate]:
    """Gap-fill developmentaid candidates via bounded rendered detail pages.

    Renders at most DEVELOPMENTAID_RENDER_CAP detail pages (candidates with
    nothing missing are skipped, order and count are preserved) and merges
    each result with apply_extracted_fields (gap-fill only — existing dates
    are never overwritten). Best-effort: never raises.
    """
    try:
        import asyncio
        from copy import deepcopy

        targets = [c for c in candidates if _candidate_needs_detail_enrichment(c)][
            :DEVELOPMENTAID_RENDER_CAP
        ]
        if not targets:
            return list(candidates)
        results = await asyncio.gather(
            *(_enrich_developmentaid_candidate_render(c) for c in targets),
            return_exceptions=True,
        )
        url_to_fields: dict[str, dict] = {}
        for candidate, result in zip(targets, results):
            if isinstance(result, dict) and result.get("title"):
                url_to_fields.setdefault(candidate.official_url, result)
        enriched: list[OpportunityCandidate] = []
        for candidate in candidates:
            fields = url_to_fields.get(candidate.official_url)
            if fields is not None:
                enriched.append(
                    apply_extracted_fields(candidate, fields, prefer_extracted_text=True)
                )
            else:
                enriched.append(deepcopy(candidate))
        return enriched
    except Exception:
        return list(candidates)


# Cap PDF text extraction: edital PDFs are short; a 300-page catalogue is not
# worth the parse time and the date lives in the first pages.
PDF_MAX_PAGES = 8


def pdf_bytes_to_text(raw: bytes) -> str:
    """Extract plain text from a PDF payload, best-effort.

    Several convocatoria publishers (FAPERJ among them) put the closing date
    only inside the bases/edital PDF. The generic detail enrichment reads HTML,
    so without this the candidate reaches the vigencia gate with no date and is
    quarantined. Returns "" when pypdf is missing or the file is unreadable —
    callers treat that as "no extra fields", never as an error.
    """
    if not raw:
        return ""
    try:
        import io

        from pypdf import PdfReader
    except Exception:
        return ""
    try:
        reader = PdfReader(io.BytesIO(raw))
        pages: list[str] = []
        for page in reader.pages[:PDF_MAX_PAGES]:
            try:
                pages.append(page.extract_text() or "")
            except Exception:
                continue
        return "\n".join(pages)
    except Exception:
        return ""
