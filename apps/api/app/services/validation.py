"""Validation utilities — pure functions, no IO except url_is_reachable.

Extracted from ``app/services.py`` (Change 3 — Architecture Refactor).
"""

from __future__ import annotations

import ipaddress
import re
import socket
import time
from functools import lru_cache
from typing import cast
from urllib.parse import urljoin, urlparse

import httpx


def is_noise_title(title: str | None) -> bool:
    """Check if an opportunity title looks like scraping noise."""
    if not title:
        return True
    cleaned = title.strip()
    if not cleaned:
        return True
    lowered = cleaned.lower()
    if "@" in cleaned:
        return True
    if lowered.startswith("http://") or lowered.startswith("https://"):
        return True
    if len(cleaned) < 6 and " " not in cleaned:
        return True
    if any(
        marker in lowered
        for marker in (
            "color:",
            "background-color:",
            "font-weight:",
            "display:",
            "justify-content:",
            ".box-address",
            ".caja",
            "budgetyearscolumns",
        )
    ):
        return True
    if "{" in cleaned or "}" in cleaned or "<style" in lowered or "<script" in lowered:
        return True
    # Navigation/chrome labels scraped as titles (auditoría 2026-10-15:
    # portales BR metían "Acesso à Informação"/"Ações e Programas").
    if lowered in {
        "acesso à informação",
        "acesso a informacao",
        "ações e programas",
        "acoes e programas",
    }:
        return True

    if cleaned == cleaned.upper() and len(cleaned) > 30:
        if re.search(r"[A-Z]{3,}\s*[-–—]\s*\d{2,}", cleaned):
            return True
    years = re.findall(r"\b(20\d{2})\b", cleaned)
    if len(years) >= 2 and len(set(years)) <= 2:
        return True
    upper_ratio = sum(1 for c in cleaned if c.isupper()) / max(len(cleaned), 1)
    if upper_ratio > 0.8 and len(cleaned) > 60 and re.search(r"\b(20\d{2})\b", cleaned):
        return True
    if re.search(
        r"\b(CONVOCATORIA|AVISO|LICITACION|LICITACIÓN|CONCURSO|PROCESO)\b",
        cleaned,
        re.IGNORECASE,
    ) and re.search(r"[A-Z]{3,}\s*[-–—]\s*\d{3,}", cleaned):
        return True
    if re.search(r"\b(cliquer ici|click here|read more|download pdf|view pdf|pdf)\b", lowered):
        return True

    informational_markers = [
        "sobre nosotros",
        "about us",
        "about the",
        "our team",
        "our mission",
        "our work",
        "quienes somos",
        "quiénes somos",
        "nuestra historia",
        "nuestro equipo",
        "directorio",
        "contacto",
        "contact us",
        "términos",
        "terms and conditions",
        "privacy policy",
        "política de privacidad",
        "politica de privacidad",
        "preguntas frecuentes",
        "faq",
        "oficina",
        "office",
        "what we do",
        "cómo trabajamos",
        "como trabajamos",
        "nuestro impacto",
        "our impact",
        "our approach",
        "nuestro enfoque",
        "transparencia",
        "transparency",
        "informes",
        "reports",
        "publicaciones",
        "publications",
        "noticias",
        "news",
        "eventos",
        "events",
        "historias",
        "stories",
        "member states",
        "estados miembros",
        "governance",
        "gobernanza",
        "partners",
        "socios",
        "aliados",
        "our leadership",
        "nuestro liderazgo",
        "director ejecutivo",
        "executive director",
        "deputy director",
        "board",
        "consejo",
    ]
    if any(marker in lowered for marker in informational_markers):
        return True
    return False


def is_noise_payload(*parts: str | None) -> bool:
    """Check if a payload looks like scraping noise."""
    title = parts[0] if parts else None
    if is_noise_title(title):
        return True
    text = " ".join(part.strip() for part in parts if part and part.strip())
    return any(
        marker in text.lower()
        for marker in (
            "color: white",
            "background-color:",
            "font-weight: bold",
            "text-decoration: underline",
            "display: flex",
            "justify-content: center",
        )
    )


def is_private_url(url: str) -> bool:
    """Check if a URL points to a private/internal address."""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        return True
    host = parsed.hostname
    if not host:
        return True
    host = host.lower()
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
        return False
    return _ip_is_blocked(ip)


def _ip_is_blocked(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


def hostname_resolves_to_private_address(host: str) -> bool:
    """Return True when DNS maps ``host`` to a private or link-local address.

    Literal IPs are evaluated directly. Resolution failures fail closed.
    """
    hostname = host.strip().lower().rstrip(".")
    if not hostname:
        return True
    try:
        return _ip_is_blocked(ipaddress.ip_address(hostname))
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(hostname, None)
    except OSError:
        return True
    if not infos:
        return True
    for info in infos:
        address = info[4][0]
        try:
            if _ip_is_blocked(ipaddress.ip_address(address)):
                return True
        except ValueError:
            return True
    return False


def is_public_http_url(url: str | None) -> bool:
    """Check if a URL is a public HTTP(S) URL."""
    if not url:
        return False
    parsed = urlparse(url)
    return parsed.scheme in {"http", "https"} and not is_private_url(url)


def is_safe_public_fetch_url(url: str | None) -> bool:
    """Public HTTP(S) URL whose hostname does not resolve to a private address."""
    if not is_public_http_url(url):
        return False
    host = urlparse(url or "").hostname
    if not host:
        return False
    return not hostname_resolves_to_private_address(host)


async def fetch_public_http_url(client: httpx.AsyncClient, url: str, *, max_hops: int = 5) -> httpx.Response:
    """GET a public URL, revalidating every redirect hop against SSRF rules."""
    current = url
    for _ in range(max_hops):
        if not is_safe_public_fetch_url(current):
            raise ValueError("URL is not a safe public HTTP(S) destination")
        response = await client.get(current, follow_redirects=False)
        if response.is_redirect:
            location = response.headers.get("location")
            if not location:
                raise ValueError("Redirect response missing Location header")
            current = urljoin(current, location)
            continue
        return response
    raise ValueError("Too many redirects")


def validate_source_url(source: object) -> None:
    """Validate a source's base URL against private-URL and allowed-domains rules."""
    # Lazy import to avoid circular dependency at module level
    from app.models import Source

    if not isinstance(source, Source):
        # Accept duck-typing for tests
        base_url = cast(str, getattr(source, "base_url", None))
        allowed_domains = cast(list[str] | None, getattr(source, "allowed_domains", None))
    else:
        base_url = source.base_url
        allowed_domains = source.allowed_domains

    if is_private_url(base_url):
        raise ValueError("Source URL is not allowed")
    host = urlparse(base_url).hostname or ""
    if allowed_domains and not any(
        host == allowed or host.endswith(f".{allowed}") for allowed in allowed_domains
    ):
        raise ValueError("Source URL host is outside the allowed domains")


# ── Sources whose URL verification is not trustworthy ────────────────────
# A plain HTTP probe (HEAD/GET, 5s timeout) is a fine dead-link detector for
# ordinary sites, but it is meaningless for hosts behind a WAF: Imperva /
# Incapsula answers with a challenge shell (or blocks HEAD outright), so
# ``async_url_is_reachable`` reports False for links that are perfectly valid.
# Prod evidence (2026-11): the caf-convocatorias connector ingested 5 correct
# opportunities with close_date and all 5 were persisted with
# ``official_url = NULL`` — the link was dropped by the probe, not by the
# source. Keys listed here opt out of acting on the probe verdict; every other
# source keeps the historical behaviour.
URL_CHECK_UNTRUSTED_SOURCE_KEYS = {
    # www.caf.com: Imperva/Incapsula challenge on the detail pages.
    "caf-convocatorias",
    # www.afdb.org y www.adb.org: Cloudflare responde 403 a todo request plano,
    # incluidas las fichas, así que el probe no puede distinguir una URL viva
    # de una muerta. Medido en producción: las 3 filas de AfDB quedaron sin
    # official_url por esta causa.
    "afdb-current-solicitations",
    "adb-business-opportunities",
    # ted.europa.eu: responde 405 + challenge de AWS WAF a todo request plano,
    # así que el probe anularía un link válido (mismo caso que CAF/AfDB/ADB).
    "ted-search",
    # thebritishacademy.ac.uk: httpx recibe 403 por fingerprint TLS y el
    # conector usa render; el probe HTTP plano anula URLs válidas (medido: 3
    # filas y 0 con URL).
    "british-academy",
    # era-learn.eu: medido 2026-11-18, 3 filas y 0 con URL; el probe HTTP plano
    # no alcanza sus fichas.
    "era-learn",
    # arc-australia: inalcanzable (timeouts HTTPS/HTTP, robots ilegible).
    # nwo-netherlands y ncn-poland: WAF intermitente (403/302 en ráfaga).
    "arc-australia",
    "nwo-netherlands",
    "ncn-poland",
    # www.fundsforngos.org: Cloudflare managed challenge incluso al navegador.
    "fundsforngos",
    # canada.ca: Akamai descarta el HTTP plano desde esta red; las fichas viven
    # en nserc-crsng / sshrc-crsh / researchenet, así que el probe no decide.
    "canada-research-calendar",
}


def url_check_is_untrusted(source_key: str | None) -> bool:
    """True when a reachability probe verdict must not be acted on."""
    return bool(source_key) and source_key in URL_CHECK_UNTRUSTED_SOURCE_KEYS


# Statuses that an anti-bot/WAF layer answers with instead of the page: the
# plain probe learned nothing about the resource, so the browser-fingerprint
# fallback is worth one extra request. Any other answer (200, 404, 410…) is a
# verdict and must not be re-probed into "alive".
_PROBE_INCONCLUSIVE_STATUS_CODES: frozenset[int] = frozenset({401, 403, 405, 406, 429, 451, 501})


_url_cache: dict[str, tuple[bool, float]] = {}
_url_cache_ttl_seconds: float = 24 * 3600
_url_cache_maxsize: int = 4096


def _get_cached_url(url: str) -> bool | None:
    entry = _url_cache.get(url)
    if entry is None:
        return None
    value, ts = entry
    if (time.monotonic() - ts) < _url_cache_ttl_seconds:
        return value
    _url_cache.pop(url, None)
    return None


def _set_cached_url(url: str, value: bool) -> None:
    if len(_url_cache) >= _url_cache_maxsize:
        oldest = next(iter(_url_cache))
        _url_cache.pop(oldest, None)
    _url_cache[url] = (value, time.monotonic())


def _clear_url_cache() -> None:
    _url_cache.clear()


async def async_url_is_reachable(url: str) -> bool:
    """Async non-blocking variant — uses shared AsyncClient pool with 24h TTL cache.

    When plain httpx cannot confirm the link (403/anti-bot fingerprint, TLS
    rejection, timeout), retry once with curl_cffi's browser fingerprint. A
    WAF that blocks the probe but serves the page must not null a valid
    ``official_url``; the extra request only happens on failure and the verdict
    is cached for 24h.

    A plain probe that did receive a definitive HTTP verdict (200, 404, 410…)
    has settled the question: a browser-fingerprint retry would only turn a
    genuinely removed page (soft-404 served as 200 to non-browser clients is
    rare, but a real 404 is authoritative) back into "alive". The fallback is
    therefore limited to inconclusive answers, i.e. no response at all or an
    anti-bot status.
    """
    if not is_public_http_url(url):
        return False
    cached = _get_cached_url(url)
    if cached is not None:
        return cached
    result = False
    settled = False
    try:
        from app.core.http_client import http_client

        client = await http_client()
        headers = {"User-Agent": "ConvocaRadar/1.0"}
        hostname = (urlparse(url).hostname or "").lower()
        if hostname in {"ascun.org.co", "www.ascun.org.co"}:
            # ASCUN: HEAD often takes >5s while GET succeeds faster. Send one
            # streamed GET (headers only, no article download) with a bounded
            # 10-second timeout instead of marking valid links as dead.
            async with client.stream(
                "GET", url, follow_redirects=True, timeout=10.0, headers=headers
            ) as response:
                status_code = response.status_code
        else:
            response = await client.head(url, follow_redirects=True, timeout=5.0, headers=headers)
            if response.status_code in {405, 501}:
                response = await client.get(
                    url, follow_redirects=True, timeout=5.0, headers=headers
                )
            status_code = response.status_code
        result = 200 <= status_code < 400
        settled = status_code not in _PROBE_INCONCLUSIVE_STATUS_CODES
    except httpx.HTTPError:
        result = False
    if not result and not settled:
        try:
            from app.connectors.common import curl_cffi_is_reachable

            result = await curl_cffi_is_reachable(url)
        except Exception:
            result = False
    _set_cached_url(url, result)
    return result


def url_is_reachable(url: str) -> bool:
    """Sync wrapper — kept for backward compat (blocking). Prefer async_url_is_reachable.

    Uses TTL cache shared with async variant to avoid duplicate HEADs.
    """
    if not is_public_http_url(url):
        return False
    cached = _get_cached_url(url)
    if cached is not None:
        return cached
    try:
        from app.core.http_client import sync_http_client

        client = sync_http_client()
        headers = {"User-Agent": "ConvocaRadar/1.0"}
        response = client.head(url, follow_redirects=True, timeout=5.0, headers=headers)
        if response.status_code in {405, 501}:
            response = client.get(url, follow_redirects=True, timeout=5.0, headers=headers)
        result = 200 <= response.status_code < 400
        _set_cached_url(url, result)
        return result
    except httpx.HTTPError:
        _set_cached_url(url, False)
        return False


# Keep lru_cache compatibility for tests that call cache_clear/cache_info
try:
    _lru = lru_cache(maxsize=4096)(lambda x: x)  # dummy to expose type
except Exception:
    pass

# Expose cache helpers on sync function for test compatibility
url_is_reachable.cache_clear = _clear_url_cache  # type: ignore[attr-defined]
url_is_reachable.cache_info = lambda: None  # type: ignore[attr-defined]


def slugify(value: str) -> str:
    """Convert a string to a URL-safe slug."""
    value = re.sub(r"[^a-zA-Z0-9]+", "-", value.lower()).strip("-")
    return value or "item"


def normalize_official_url(url: str | None) -> str | None:
    """Normalize a URL to its canonical form."""
    if not url:
        return None
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    path = parsed.path.rstrip("/") or "/"
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{path}"
