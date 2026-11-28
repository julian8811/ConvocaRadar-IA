"""Pillar 5 service: Self-healing CSS selector diagnostics for HTML sources."""

from __future__ import annotations

import re

import httpx
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.models import Source
from app.services.validation import is_public_http_url

_CANDIDATE_SELECTORS = [
    "article",
    ".convocatoria",
    ".views-row",
    ".card",
    "li.list-group-item",
    ".elementor-post",
    ".post",
    ".entry",
    "table tbody tr",
    "main ul li",
    "section ul li",
    "div[class*='convoca']",
    "div[class*='call']",
    "a[href*='convocatoria']",
]

_WAF_MARKERS = (
    "cf-browser-verification",
    "cloudflare",
    "incapsula",
    "imperva",
    "_cf_chl_",
    "attention required",
    "access denied",
    "g-recaptcha",
    "hcaptcha",
)

_CALL_HINTS = (
    "convocatoria",
    "beca",
    "estimulo",
    "estímulo",
    "financi",
    "subvencion",
    "subvención",
    "fondo",
    "grant",
    "call",
    "fomento",
    "innovacion",
    "innovación",
    "investigacion",
    "investigación",
)


def inspect_html_selectors(
    source_id: str,
    tested_url: str,
    html_text: str,
    *,
    http_status: int | None,
    current_selectors: dict,
) -> dict:
    """Analyze fetched HTML with selectolax and rank candidate container/item CSS selectors."""
    lower_html = (html_text or "").lower()
    waf_suspected = any(marker in lower_html for marker in _WAF_MARKERS) or (
        http_status in {403, 429, 503}
    )

    tree = HTMLParser(html_text or "")
    candidates: list[dict] = []
    seen_signatures: set[tuple[str, tuple[str, ...]]] = set()

    for selector in _CANDIDATE_SELECTORS:
        try:
            nodes = tree.css(selector)
        except Exception:
            continue
        if not nodes:
            continue
        sample_titles: list[str] = []
        link_count = 0
        keyword_hits = 0
        for node in nodes[:30]:
            anchor = node if node.tag == "a" else node.css_first("a[href]")
            if anchor is not None:
                link_count += 1
            text = re.sub(r"\s+", " ", node.text(strip=True) or "").strip()
            if len(text) >= 12:
                short = text[:120]
                if short not in sample_titles and len(sample_titles) < 4:
                    sample_titles.append(short)
                low = text.lower()
                if any(hint in low for hint in _CALL_HINTS):
                    keyword_hits += 1

        if not sample_titles and link_count == 0:
            continue

        sig = (selector, tuple(sample_titles[:2]))
        if sig in seen_signatures:
            continue
        seen_signatures.add(sig)

        match_count = len(nodes)
        score = 0.15
        if 2 <= match_count <= 50:
            score += 0.30
        elif match_count == 1:
            score += 0.10
        else:
            score += 0.15
        if link_count > 0:
            score += min(0.30, (link_count / max(min(match_count, 10), 1)) * 0.30)
        if keyword_hits > 0:
            score += min(0.25, keyword_hits * 0.08)

        candidates.append(
            {
                "selector": selector,
                "match_count": match_count,
                "link_count": link_count,
                "sample_titles": sample_titles,
                "confidence": round(min(1.0, score), 2),
            }
        )

    candidates.sort(key=lambda item: (-item["confidence"], -item["link_count"], item["selector"]))
    top_candidates = candidates[:8]

    if waf_suspected:
        diagnosis = (
            "Se detectó probable bloqueo WAF/captcha o respuesta restringida; "
            "considera habilitar modo navegador o revisar encabezados."
        )
    elif not html_text.strip() or len(html_text.strip()) < 250:
        diagnosis = "El HTML recibido está vacío o es demasiado corto (posible SPA renderizada en cliente)."
    elif top_candidates:
        diagnosis = (
            f"Se identificaron {len(top_candidates)} selectores candidatos; "
            f"el más sólido es '{top_candidates[0]['selector']}' con {top_candidates[0]['match_count']} nodos."
        )
    else:
        diagnosis = "Página accesible, pero no se detectaron listas o tarjetas claras con los patrones estándar."

    return {
        "source_id": source_id,
        "tested_url": tested_url,
        "http_status": http_status,
        "reachable": bool(http_status and 200 <= http_status < 400),
        "waf_suspected": waf_suspected,
        "diagnosis": diagnosis,
        "current_selectors": current_selectors or {},
        "candidates": top_candidates,
        "applied": False,
    }


async def diagnose_source_selectors(source: Source, *, url: str | None = None) -> dict:
    """Fetch source page HTML and run CSS selector diagnostics."""
    tested_url = (url or source.base_url or "").strip()
    if not is_public_http_url(tested_url):
        raise ValueError("Source URL is not a valid public HTTP(S) URL")

    current_selectors = {}
    if isinstance(source.connector_config, dict):
        current_selectors = dict(
            source.connector_config.get("selectors")
            or {
                k: v
                for k, v in source.connector_config.items()
                if "selector" in str(k).lower()
            }
        )

    headers = {"User-Agent": "ConvocaRadar-SelectorDoctor/1.0"}
    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True, headers=headers) as client:
            resp = await client.get(tested_url)
            html_text = resp.text[:400_000]
            return inspect_html_selectors(
                source.id,
                str(resp.url),
                html_text,
                http_status=resp.status_code,
                current_selectors=current_selectors,
            )
    except Exception as exc:
        return {
            "source_id": source.id,
            "tested_url": tested_url,
            "http_status": None,
            "reachable": False,
            "waf_suspected": False,
            "diagnosis": f"Error de conexión al inspeccionar fuente: {exc.__class__.__name__}",
            "current_selectors": current_selectors,
            "candidates": [],
            "applied": False,
        }
