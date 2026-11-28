from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import time
import unicodedata
from dataclasses import dataclass
from html import unescape
from typing import Any

from pydantic import ValidationError

from app.core.config import effective_llm_provider, get_settings
from app.core.http_client import http_client
from app.schemas import AiOpportunityExtract

MODEL_VERSION = "local-heuristic-v2"
LOCAL_EMBEDDING_MODEL_VERSION = "local-hash-embeddings-v2"
EMBEDDING_MODEL_VERSION = MODEL_VERSION
PROMPT_VERSION = "structured-extraction-v4"

# ── LRU cache for LLM extraction by hash(raw_text) (022 P2) ─────────────────
_LLM_CACHE: dict[str, AIExtraction] = {}
_LLM_CACHE_ORDER: list[str] = []  # LRU order, oldest first


def _llm_cache_key(text: str) -> str:
    return hashlib.sha256(text[:12000].encode("utf-8")).hexdigest()


def _llm_cache_get(key: str) -> AIExtraction | None:
    hit = _LLM_CACHE.get(key)
    if hit is not None:
        # move to end (most recent)
        try:
            _LLM_CACHE_ORDER.remove(key)
        except ValueError:
            pass
        _LLM_CACHE_ORDER.append(key)
    return hit


def _llm_cache_set(key: str, value: AIExtraction) -> None:
    from app.core.config import get_settings as _gs

    try:
        max_size = int(_gs().extraction_llm_cache_size)
    except Exception:
        max_size = 256
    if key in _LLM_CACHE:
        try:
            _LLM_CACHE_ORDER.remove(key)
        except ValueError:
            pass
    _LLM_CACHE[key] = value
    _LLM_CACHE_ORDER.append(key)
    while len(_LLM_CACHE_ORDER) > max_size:
        oldest = _LLM_CACHE_ORDER.pop(0)
        _LLM_CACHE.pop(oldest, None)


def clear_llm_cache() -> None:
    _LLM_CACHE.clear()
    _LLM_CACHE_ORDER.clear()

COUNTRY_RULES: list[tuple[str, str]] = [
    ("colombia", "Colombia"),
    ("united states", "United States"),
    ("usa", "United States"),
    ("u.s.", "United States"),
    ("european union", "European Union"),
    ("europa", "European Union"),
    ("chile", "Chile"),
    ("peru", "Peru"),
    ("mexico", "Mexico"),
    ("brazil", "Brazil"),
    ("argentina", "Argentina"),
    ("spain", "Spain"),
]

CATEGORY_RULES: list[tuple[str, list[str]]] = [
    ("innovation", ["innovation", "innovacion", "startup", "tech", "technology"]),
    ("research", ["research", "investigacion", "science", "ciencia"]),
    ("cooperation", ["cooperation", "cooperacion", "partnership", "collaboration"]),
    ("education", ["education", "learning", "beca", "scholarship", "students"]),
    ("federal funding", ["grants.gov", "federal", "funding", "grant", "subsidy"]),
]

REQUIREMENT_PATTERNS = [
    r"\bmust\b.*",
    r"\brequires?\b.*",
    r"\brequisito[s]?\b.*",
    r"\bdebe[n]?\b.*",
]

DOCUMENT_PATTERNS = [
    r"\bdocument[s]?\b.*",
    r"\bannex(?:e|es)?\b.*",
    r"\banexo[s]?\b.*",
    r"\bproposal\b.*",
    r"\bform\b.*",
]

DATE_PATTERNS = [
    r"\b(\d{4}-\d{2}-\d{2})\b",
    r"\b(\d{1,2}/\d{1,2}/\d{4})\b",
    r"\b([A-Z][a-z]{2,8}\s+\d{1,2},\s+\d{4})\b",
]


@dataclass
class AIExtraction:
    data: dict[str, Any]
    confidence: float
    provider: str


def normalize_text(value: str | None) -> str:
    text = unescape(value or "")
    text = re.sub(r"<style[\s\S]*?</style>", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"<script[\s\S]*?</script>", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"```[\s\S]*?```", " ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(
        r"(?im)^\s*(?:color|background-color|font-weight|font-size|display|justify-content|text-decoration|margin|padding)\s*:\s*[^;]+;?\s*$",
        " ",
        text,
    )
    text = re.sub(r"(?im)^\s*[.#][\w-]+\s*\{[^}]*\}\s*$", " ", text)
    text = re.sub(r"(?im)^\s*\{[^}]*\}\s*$", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _normalize_for_rules(value: str | None) -> str:
    normalized = unicodedata.normalize("NFKD", normalize_text(value))
    stripped = "".join(char for char in normalized if not unicodedata.combining(char))
    return stripped.lower()


def _split_lines(text: str) -> list[str]:
    return [normalize_text(line) for line in text.splitlines() if normalize_text(line)]


def _looks_like_noise_line(value: str) -> bool:
    lowered = _normalize_for_rules(value)
    return (
        lowered.startswith("http://")
        or lowered.startswith("https://")
        or any(
            marker in lowered
            for marker in (
                "color:",
                "background-color:",
                "font-weight:",
                "font-size:",
                "display:",
                "justify-content:",
                "text-decoration:",
                "budgetyearscolumns",
                "plannedopeningdate",
                "deadlinedate",
                "expectedgrants",
            )
        )
        or "{" in value
        or "}" in value
    )


def _extract_keyword_matches(text: str) -> list[str]:
    lowered = _normalize_for_rules(text)
    matches: list[str] = []
    for category, keywords in CATEGORY_RULES:
        if any(_normalize_for_rules(keyword) in lowered for keyword in keywords):
            matches.append(category)
    return matches


def infer_language(text: str, fallback: str = "en") -> str:
    normalized = _normalize_for_rules(text)
    if not normalized:
        return fallback
    spanish_signals = sum(
        1
        for token in [
            " convocatoria ",
            " requisitos ",
            " cierre ",
            " financi",
            " innovacion ",
            " investig",
            " beca ",
            " postulacion ",
            " elegible ",
        ]
        if token in f" {normalized} "
    )
    english_signals = sum(
        1
        for token in [
            " call ",
            " funding ",
            " deadline ",
            " requirements ",
            " eligible ",
            " scholarship ",
            " innovation ",
            " research ",
            " application ",
        ]
        if token in f" {normalized} "
    )
    portuguese_signals = sum(
        1
        for token in [
            " inscricoes ",
            " inscricoes ate ",
            " pesquisa ",
            " universidade ",
            " bolsa ",
            " edital ",
            " financiamento ",
            " desenvolvimento ",
        ]
        if token in f" {normalized} "
    )
    if portuguese_signals > max(spanish_signals, english_signals):
        return "pt"
    if spanish_signals > english_signals:
        return "es"
    if english_signals > spanish_signals:
        return "en"
    return fallback


def _extract_country(text: str) -> str:
    lowered = _normalize_for_rules(text)
    for needle, country in COUNTRY_RULES:
        if _normalize_for_rules(needle) in lowered:
            return country
    return "Por validar"


def _extract_title(text: str) -> str:
    lines = _split_lines(text)
    if lines:
        for line in lines[:8]:
            if 8 <= len(line) <= 160 and not _looks_like_noise_line(line):
                return line
    for pattern in [r"^#{1,3}\s+(.+)$", r"^[A-Z][^\n]{10,150}$"]:
        match = re.search(pattern, text, flags=re.MULTILINE)
        if match:
            candidate = normalize_text(match.group(1) if match.lastindex else match.group(0))
            if candidate and not _looks_like_noise_line(candidate):
                return candidate[:160]
    sentences = re.split(r"(?<=[.!?])\s+", normalize_text(text))
    for sentence in sentences:
        candidate = normalize_text(sentence)
        if candidate and not _looks_like_noise_line(candidate):
            return candidate[:160]
    return "Convocatoria detectada"


def _extract_date(text: str) -> str | None:
    for pattern in DATE_PATTERNS:
        match = re.search(pattern, text)
        if match:
            return match.group(1)
    return None


def _extract_amount(text: str) -> str | None:
    amount_patterns = [
        r"USD\s?[\d.,]+(?:\s?(?:million|m|k))?",
        r"EUR\s?[\d.,]+(?:\s?(?:million|m|k))?",
        r"COP\s?[\d.,]+",
        r"\$\s?[\d.,]+(?:\s?(?:COP|USD|EUR))?",
    ]
    for pattern in amount_patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            return normalize_text(match.group(0))
    return None


def _extract_bullets(text: str, patterns: list[str], *, limit: int = 5) -> list[str]:
    lines = _split_lines(text)
    items: list[str] = []
    for line in lines:
        lowered = _normalize_for_rules(line)
        if any(re.search(pattern, lowered, flags=re.IGNORECASE) for pattern in patterns):
            cleaned = re.sub(r"^[•\-\*]\s*", "", line).strip(" :-")
            if cleaned and cleaned not in items:
                items.append(cleaned)
        if len(items) >= limit:
            break
    return items


def _extract_summary(text: str) -> str:
    normalized = normalize_text(text)
    if not normalized:
        return "Resumen pendiente de contenido suficiente."
    sentences = [
        sentence
        for sentence in re.split(r"(?<=[.!?])\s+", normalized)
        if sentence and not _looks_like_noise_line(sentence)
    ]
    if not sentences:
        return "Resumen pendiente de contenido suficiente."
    return " ".join(sentences[:3])[:600]


def _risk_flags(text: str, confidence: float) -> list[str]:
    flags: list[str] = []
    lowered = _normalize_for_rules(text)
    if "deadline" not in lowered and "cierre" not in lowered and "close" not in lowered:
        flags.append("No se detectó una fecha de cierre clara.")
    if confidence < 0.7:
        flags.append("La extracción automática tiene confianza media.")
    if "manual review" in lowered or "revisar manualmente" in lowered:
        flags.append("La convocatoria requiere revisión manual.")
    if "eligibility" in lowered or "elegible" in lowered:
        flags.append("Se detectan restricciones de elegibilidad.")
    return flags or ["Revisión automática pendiente."]


def _recommendation(
    confidence: float, categories: list[str], risk_flags: list[str]
) -> tuple[str, str]:
    if confidence >= 0.82 and "research" in categories:
        return "Alta prioridad para revisión.", "high"
    if confidence >= 0.68:
        if risk_flags:
            return "Revisar manualmente antes de aplicar.", "medium"
        return "Compatible con revisión rápida.", "medium"
    if confidence >= 0.45:
        return "Guardar para seguimiento y depuración manual.", "low"
    return "Descartar o validar con la fuente oficial.", "not_recommended"


def _coerce_text_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [
            item for item in (normalize_text(part) for part in re.split(r"[;,|]\s*", value)) if item
        ]
    if isinstance(value, list):
        items: list[str] = []
        for item in value:
            if item is None:
                continue
            text = normalize_text(str(item))
            if text and text not in items:
                items.append(text)
        return items
    return [normalize_text(str(value))]


def _normalize_categories(value: Any) -> list[str]:
    categories: list[str] = []
    for item in _coerce_text_list(value):
        parts = re.split(r"\s+(?:and|y|e)\s+|[/&+]", item)
        for part in parts:
            category = normalize_text(part).strip(" -_")
            if category and category not in categories:
                categories.append(category)
    return categories


def _normalize_remote_extraction(payload: dict[str, Any]) -> dict[str, Any]:
    mapped = dict(payload)
    if "category" not in mapped and "categories" in mapped:
        mapped["category"] = mapped.pop("categories")
    if "risks" not in mapped and "risk_flags" in mapped:
        mapped["risks"] = mapped.pop("risk_flags")
    if "documents_required" not in mapped and "documents" in mapped:
        mapped["documents_required"] = mapped.pop("documents")
    if "matched_keywords" not in mapped and "keywords" in mapped:
        mapped["matched_keywords"] = mapped.pop("keywords")
    if "confidence" in mapped:
        try:
            mapped["confidence"] = round(min(max(float(mapped["confidence"]), 0.0), 1.0), 2)
        except (TypeError, ValueError):
            mapped["confidence"] = 0.0
    mapped["title"] = normalize_text(str(mapped.get("title") or "")) or "Convocatoria detectada"
    mapped["entity"] = normalize_text(str(mapped.get("entity") or "")) or "Entidad por validar"
    mapped["country"] = normalize_text(str(mapped.get("country") or "")) or "Por validar"
    mapped["summary"] = normalize_text(str(mapped.get("summary") or ""))
    mapped["recommendation"] = normalize_text(str(mapped.get("recommendation") or ""))
    mapped["status"] = normalize_text(str(mapped.get("status") or "")) or "unknown"
    mapped["category"] = _normalize_categories(mapped.get("category"))
    mapped["requirements"] = _coerce_text_list(mapped.get("requirements"))
    mapped["documents_required"] = _coerce_text_list(mapped.get("documents_required"))
    mapped["risks"] = _coerce_text_list(mapped.get("risks"))
    mapped["matched_keywords"] = _coerce_text_list(mapped.get("matched_keywords"))
    mapped["extraction_notes"] = _coerce_text_list(mapped.get("extraction_notes"))
    mapped["priority"] = normalize_text(str(mapped.get("priority") or "")) or "medium"
    mapped["risk_level"] = normalize_text(str(mapped.get("risk_level") or "")) or "medium"
    # v4 fields — normalize but allow absent (backward compat)
    if mapped.get("open_date") is not None:
        mapped["open_date"] = normalize_text(str(mapped.get("open_date") or "")) or None
    else:
        mapped["open_date"] = None
    if mapped.get("funding_amount_raw") is not None:
        mapped["funding_amount_raw"] = normalize_text(str(mapped.get("funding_amount_raw") or "")) or None
    if mapped.get("funding_amount_currency") is not None:
        val = normalize_text(str(mapped.get("funding_amount_currency") or "")).upper()
        mapped["funding_amount_currency"] = val or None
    if "funding_amount_value" in mapped and mapped["funding_amount_value"] is not None:
        try:
            mapped["funding_amount_value"] = float(mapped["funding_amount_value"])
        except (TypeError, ValueError):
            mapped["funding_amount_value"] = None
    remote_model = get_settings().chat_model or get_settings().llm_model
    mapped["model_version"] = normalize_text(str(mapped.get("model_version") or remote_model))
    mapped["provider"] = normalize_text(str(mapped.get("provider") or get_settings().llm_provider))
    mapped["prompt_version"] = normalize_text(str(mapped.get("prompt_version") or PROMPT_VERSION))
    mapped["extraction_strategy"] = normalize_text(
        str(mapped.get("extraction_strategy") or "remote")
    )
    return mapped


# E25: bounded 429 retry for the remote LLM client (Groq free-tier
# rate limits). Initial attempt + up to 3 retries with exponential backoff
# (5s/15s/30s, or the server's Retry-After when present); when 429 persists
# the call degrades to None so the caller falls back to the local heuristic
# instead of raising. Non-429 failures keep the old raise path.
_LLM_429_MAX_RETRIES: int = 3
_LLM_429_BACKOFF_SECONDS: tuple[float, ...] = (5.0, 15.0, 30.0)
_LLM_429_RETRY_AFTER_CAP: float = 60.0
_LLM_429_COOLDOWN_SECONDS: float = 600.0
_LLM_429_COOLDOWN_UNTIL: dict[tuple[str, str], float] = {}


def reset_llm_429_cooldown() -> None:
    """Clear active remote LLM 429 cooldown state (used between tests)."""
    _LLM_429_COOLDOWN_UNTIL.clear()


def _raw_retry_after_delay(response: Any) -> float | None:
    """Return uncapped numeric Retry-After header in seconds, or None if absent."""
    try:
        headers = getattr(response, "headers", None) or {}
        raw = headers.get("retry-after")
        if raw is None:
            return None
        delay = float(str(raw).strip())
    except (TypeError, ValueError):
        return None
    if delay < 0:
        return None
    return delay


def _retry_after_delay(response: Any) -> float | None:
    """Return the server's Retry-After delay in seconds, or None if absent."""
    delay = _raw_retry_after_delay(response)
    if delay is None:
        return None
    return min(delay, _LLM_429_RETRY_AFTER_CAP)


async def _call_llm(text: str) -> dict[str, Any] | None:
    settings = get_settings()
    provider = effective_llm_provider(settings.llm_provider)
    if provider == "local" or not settings.llm_api_key:
        return None
    cooldown_key = (provider, settings.llm_api_key)
    if time.monotonic() < _LLM_429_COOLDOWN_UNTIL.get(cooldown_key, 0.0):
        return None

    system_prompt = (
        "Eres un extractor estructurado para convocatorias de financiacion. "
        f"Devuelve exclusivamente JSON valido usando el esquema version {PROMPT_VERSION}. "
        "Campos obligatorios: title, entity, country, category, status, close_date, requirements, documents_required, "
        "summary, risks, recommendation, confidence, matched_keywords, risk_level, priority, extraction_notes. "
        "Campos v4 (obligatorios, null si ausente): open_date (ISO 8601 YYYY-MM-DD), "
        "funding_amount_raw (texto original), funding_amount_value (numero normalizado), "
        "funding_amount_currency (ISO 4217: COP, USD, EUR, BRL, MXN, GBP). "
        "Fechas en ISO 8601 sin inventar: si no hay evidencia, null. "
        "Montos: normaliza separadores locales (CO: 1.234.567,50 -> 1234567.5) y devuelve valor numerico + moneda. "
        "Bare $ en contexto Colombia/.gov.co -> COP. "
        "Incluye prompt_version, model_version, provider y extraction_strategy si puedes."
    )
    payload = {
        "model": settings.chat_model or settings.llm_model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": text[:12000]},
        ],
        "temperature": 0.1,
        "max_tokens": 1536,
        "response_format": {"type": "json_object"},
    }
    client = await http_client()
    response = None
    for attempt in range(_LLM_429_MAX_RETRIES + 1):
        try:
            response = await client.post(
                f"{settings.llm_api_base.rstrip('/')}/chat/completions",
                headers={
                    "Authorization": f"Bearer {settings.llm_api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=settings.llm_timeout_seconds,
            )
            response.raise_for_status()
        except Exception as exc:
            resp_obj = getattr(exc, "response", None)
            status = getattr(resp_obj, "status_code", None)
            if status != 429:
                raise
            raw_delay = _raw_retry_after_delay(resp_obj)
            if raw_delay is not None and raw_delay > _LLM_429_RETRY_AFTER_CAP:
                _LLM_429_COOLDOWN_UNTIL[cooldown_key] = time.monotonic() + min(
                    raw_delay, _LLM_429_COOLDOWN_SECONDS
                )
                return None
            if attempt >= _LLM_429_MAX_RETRIES:
                # 429 persists after all retries: enter cooldown and degrade to
                # the local fallback instead of raising.
                _LLM_429_COOLDOWN_UNTIL[cooldown_key] = (
                    time.monotonic() + _LLM_429_COOLDOWN_SECONDS
                )
                return None
            delay = min(raw_delay, _LLM_429_RETRY_AFTER_CAP) if raw_delay is not None else None
            if delay is None:
                delay = _LLM_429_BACKOFF_SECONDS[min(attempt, len(_LLM_429_BACKOFF_SECONDS) - 1)]
            await asyncio.sleep(delay)
            continue
        break
    if response is None:
        return None
    data = response.json()
    content = (((data.get("choices") or [{}])[0]).get("message") or {}).get("content")
    if not content:
        raise RuntimeError(f"Remote LLM provider {provider!r} returned no content")
    if isinstance(content, dict):
        return content
    if not isinstance(content, str):
        raise RuntimeError(f"Remote LLM provider {provider!r} returned unsupported content")
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        # Some compatible providers wrap JSON in markdown or add a short preface.
        # Decode the first complete object without accepting a local fallback.
        object_start = content.find("{")
        if object_start >= 0:
            try:
                parsed, _ = json.JSONDecoder().raw_decode(content[object_start:])
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                pass
        raise RuntimeError(f"Remote LLM provider {provider!r} returned invalid JSON")


_NARRATIVE_SECTION_KEYS = (
    "eligible_applicants",
    "requirements",
    "documents_required",
    "evaluation_criteria",
    "restrictions",
)


def _extract_narrative_sections(text: str) -> dict[str, list[str]]:
    """Extract the labelled narrative sections of a call for proposals.

    Delegates to the shared connector extractors so scraped and enriched data
    are produced by the same rules. Never raises: a failure here must degrade
    to empty lists rather than lose the whole extraction.
    """
    empty: dict[str, list[str]] = {key: [] for key in _NARRATIVE_SECTION_KEYS}
    if not text:
        return empty
    try:
        from app.connectors.common import (
            extract_documents_required,
            extract_eligibility,
            extract_evaluation_criteria,
            extract_requirements,
            extract_restrictions,
        )
    except Exception:  # pragma: no cover — defensive import guard
        return empty
    extractors = {
        "eligible_applicants": extract_eligibility,
        "requirements": extract_requirements,
        "documents_required": extract_documents_required,
        "evaluation_criteria": extract_evaluation_criteria,
        "restrictions": extract_restrictions,
    }
    result: dict[str, list[str]] = {}
    for key, extractor in extractors.items():
        try:
            result[key] = list(extractor(text) or [])
        except Exception:
            result[key] = []
    return result


def _extract_funding_value(text: str) -> tuple[float | None, str | None]:
    """Normalize a funding amount to (value, ISO currency) using shared rules."""
    if not text:
        return None, None
    try:
        from app.connectors.common import extract_funding_details

        _raw, value, currency = extract_funding_details(text)
        return value, currency
    except Exception:
        return None, None


def build_local_extraction(text: str) -> dict[str, Any]:
    normalized = normalize_text(text)
    title = _extract_title(text)
    categories = _extract_keyword_matches(normalized) or ["innovation"]
    country = _extract_country(normalized)
    amount = _extract_amount(normalized)
    # Section-aware extraction runs on the ORIGINAL text: normalize_text
    # collapses newlines, and these helpers rely on line and paragraph breaks
    # to find where a labelled section ends.
    sections = _extract_narrative_sections(text)
    requirements = sections["requirements"] or _extract_bullets(normalized, REQUIREMENT_PATTERNS)
    documents_required = sections["documents_required"] or _extract_bullets(
        normalized, DOCUMENT_PATTERNS
    )
    funding_value, funding_currency = _extract_funding_value(text)
    close_date = _extract_date(normalized)
    # v4: open_date via second date heuristic, funding normalized locally
    # Local fallback: open_date None unless two dates found
    open_date: str | None = None
    try:
        # naive: find all ISO-like dates; if >=2, first is open
        _all = re.findall(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}/\d{1,2}/\d{4}\b", normalized)
        if len(_all) >= 2:
            # parse second as close, first as open — reuse _extract_date ordering
            open_date = _all[0]  # may be non-ISO, kept as raw
    except Exception:
        open_date = None
    confidence = 0.52
    if len(normalized) > 200:
        confidence += 0.08
    if categories:
        confidence += min(len(categories) * 0.08, 0.24)
    if requirements:
        confidence += 0.08
    if documents_required:
        confidence += 0.08
    if country != "Por validar":
        confidence += 0.06
    confidence = round(min(confidence, 0.95), 2)
    risk_flags = _risk_flags(normalized, confidence)
    recommendation, priority = _recommendation(confidence, categories, risk_flags)
    language = infer_language(normalized)
    extraction_notes = [
        "Structured extraction generated locally.",
        f"Matched keywords: {', '.join(categories)}"
        if categories
        else "No category keywords detected.",
        f"Confidence basis: {len(normalized)} chars, {len(requirements)} requirements, {len(documents_required)} documents.",
    ]
    return {
        "title": title,
        "entity": "Entidad por validar",
        "country": country,
        "category": categories[:5],
        "status": "unknown" if close_date is None else "open",
        "close_date": close_date,
        "open_date": open_date,
        "requirements": requirements[:5] or ["Validar requisitos en la fuente oficial"],
        "documents_required": documents_required[:5] or ["Documento oficial de la convocatoria"],
        "eligible_applicants": sections["eligible_applicants"][:8],
        "evaluation_criteria": sections["evaluation_criteria"][:8],
        "restrictions": sections["restrictions"][:8],
        "summary": _extract_summary(normalized),
        "risks": risk_flags,
        "recommendation": recommendation,
        "confidence": confidence,
        "matched_keywords": categories[:8],
        "risk_level": "medium" if risk_flags else "low",
        "priority": priority,
        "funding_amount_raw": amount,
        "funding_amount_value": funding_value,
        "funding_amount_currency": funding_currency,
        "extraction_notes": extraction_notes,
        "model_version": MODEL_VERSION,
        "provider": "local",
        "prompt_version": PROMPT_VERSION,
        "extraction_strategy": "local-heuristic",
        "language": language,
    }


LLM_BATCH_SIZE = 20


async def _extract_one_with_fallback(text: str) -> AIExtraction:
    """Single extraction with local-first fallback — extracted for batch reuse."""
    cache_key = _llm_cache_key(text)
    cached = _llm_cache_get(cache_key)
    if cached is not None:
        return cached
    try:
        remote = await _call_llm(text)
    except Exception:
        remote = None
    if remote:
        normalized = build_local_extraction(text)
        merged = {**normalized, **_normalize_remote_extraction(remote)}
        merged.setdefault("model_version", MODEL_VERSION)
        merged.setdefault("provider", get_settings().llm_provider)
        merged.setdefault("prompt_version", PROMPT_VERSION)
        merged.setdefault("extraction_strategy", "remote-llm")
        confidence = float(merged.get("confidence") or normalized["confidence"])
        merged["confidence"] = round(min(max(confidence, 0.0), 1.0), 2)
        if not merged.get("matched_keywords"):
            merged["matched_keywords"] = normalized["matched_keywords"]
        if not merged.get("risk_level"):
            merged["risk_level"] = normalized["risk_level"]
        if not merged.get("priority"):
            merged["priority"] = normalized["priority"]
        if not merged.get("summary"):
            merged["summary"] = normalized["summary"]
        try:
            validated = AiOpportunityExtract.model_validate(merged).model_dump()
        except ValidationError:
            return AIExtraction(
                data=normalized, confidence=normalized["confidence"], provider="local"
            )
        validated.setdefault("language", normalized["language"])
        validated.setdefault("model_version", MODEL_VERSION)
        validated.setdefault("provider", get_settings().llm_provider)
        validated.setdefault("prompt_version", PROMPT_VERSION)
        validated.setdefault("extraction_strategy", "remote-llm")
        result = AIExtraction(
            data={**merged, **validated},
            confidence=merged["confidence"],
            provider=str(merged["provider"]),
        )
        _llm_cache_set(cache_key, result)
        return result
    local = build_local_extraction(text)
    result_local = AIExtraction(data=local, confidence=local["confidence"], provider="local")
    _llm_cache_set(cache_key, result_local)
    return result_local


async def extract_opportunity_structured(text: str) -> AIExtraction:
    """Single structured extraction — now delegates to _extract_one_with_fallback."""
    return await _extract_one_with_fallback(text)


async def extract_opportunities_structured_batch(
    texts: list[str], *, chunk_size: int = 20
) -> list[AIExtraction]:
    """Batch LLM extraction chunk 20 with local-first fallback and chunked retry.

    Each chunk runs concurrently via asyncio.gather; on per-item failure
    falls back to local heuristic. Respects rate limits via 0.3s backoff
    between chunks.
    """
    if not texts:
        return []
    results: list[AIExtraction] = []
    for i in range(0, len(texts), chunk_size):
        chunk = texts[i : i + chunk_size]
        # Fast path: local provider short-circuits remote entirely.
        settings = get_settings()
        if effective_llm_provider(settings.llm_provider) == "local" or not settings.llm_api_key:
            for t in chunk:
                local = build_local_extraction(t)
                results.append(AIExtraction(data=local, confidence=local["confidence"], provider="local"))
            continue
        chunk_results = await asyncio.gather(
            *(_extract_one_with_fallback(t) for t in chunk), return_exceptions=False
        )
        results.extend(chunk_results)
        if i + chunk_size < len(texts):
            await asyncio.sleep(0.15)
    return results


def summarize_opportunity_text(text: str) -> str:
    extraction = build_local_extraction(text)
    return str(extraction["summary"])


def tokenize_for_embedding(text: str) -> list[str]:
    return [token for token in re.findall(r"[a-z0-9]+", _normalize_for_rules(text)) if token]


def build_local_hash_vector(text: str, dimensions: int) -> list[float]:
    """Núcleo puro del embedding hash-local (sin red).

    T5 (fortalecer-201): extraído sin cambios del branch local de
    ``build_embedding`` para que el gateway (``app.core.ai_gateway``) reuse
    exactamente el mismo algoritmo sin duplicarlo ni alterar su semántica.
    """
    vector = [0.0] * dimensions
    tokens = tokenize_for_embedding(text)
    if not tokens:
        return vector
    for token in tokens:
        digest = hashlib.sha256(token.encode("utf-8")).digest()
        bucket = int.from_bytes(digest[:4], "big") % dimensions
        weight = 1.0 + min(len(token), 12) / 12.0
        vector[bucket] += weight
    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0:
        return vector
    return [round(value / norm, 6) for value in vector]


def embedding_model_version() -> str:
    settings = get_settings()
    provider = effective_llm_provider(settings.llm_provider)
    if provider != "local" and settings.llm_api_key and settings.embedding_model:
        return f"{provider}-{settings.embedding_model}-d{settings.embedding_dimensions}"
    return LOCAL_EMBEDDING_MODEL_VERSION


async def _call_openai_embedding(text: str, *, dimensions: int) -> list[float] | None:
    settings = get_settings()
    provider = effective_llm_provider(settings.llm_provider)
    if provider == "local" or not settings.llm_api_key or not settings.embedding_model:
        return None
    payload = {
        "model": settings.embedding_model,
        "input": text[:8000],
    }
    if provider == "openai":
        payload["dimensions"] = dimensions
    client = await http_client()
    response = await client.post(
        f"{settings.llm_api_base.rstrip('/')}/embeddings",
        headers={
            "Authorization": f"Bearer {settings.llm_api_key}",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=settings.llm_timeout_seconds,
    )
    response.raise_for_status()
    data = response.json()
    rows = data.get("data") or []
    if not rows:
        return None
    vector = rows[0].get("embedding")
    if not isinstance(vector, list):
        return None
    return [round(float(item), 6) for item in vector]


async def build_embedding(text: str, *, dimensions: int | None = None) -> list[float]:
    settings = get_settings()
    target_dimensions = dimensions or settings.embedding_dimensions or 64
    provider = effective_llm_provider(settings.llm_provider)
    if provider != "local":
        if not settings.llm_api_key or not settings.embedding_model:
            raise RuntimeError(f"Remote embedding provider {provider!r} is not fully configured")
        result = await _call_openai_embedding(text, dimensions=target_dimensions)
        if not result:
            raise RuntimeError(f"Remote embedding provider {provider!r} returned no vector")
        if len(result) != target_dimensions:
            raise RuntimeError(
                f"Remote embedding provider {provider!r} returned {len(result)} dimensions; "
                f"expected {target_dimensions}"
            )
        return result
    return build_local_hash_vector(text, target_dimensions)


def build_embedding_sync(text: str, *, dimensions: int | None = None) -> list[float]:
    from app.core.http_client import closing_per_loop_client

    return asyncio.run(closing_per_loop_client(build_embedding(text, dimensions=dimensions)))


def cosine_similarity(left: list[float], right: list[float]) -> float:
    if not left or not right or len(left) != len(right):
        return 0.0
    dot = sum(a * b for a, b in zip(left, right))
    left_norm = math.sqrt(sum(a * a for a in left))
    right_norm = math.sqrt(sum(b * b for b in right))
    if not left_norm or not right_norm:
        return 0.0
    return round(dot / (left_norm * right_norm), 4)


FACULTY_ENUM = {"F1", "F2", "F3", "F4"}
AXIS_ENUM = {"docencia", "investigacion", "extension", "internacionalizacion", "bienestar", "innovacion"}

# ── Faculty LLM rerank LRU cache (T6) ─────────────────────────────────────
_FACULTY_LLM_CACHE: dict[str, dict] = {}
_FACULTY_LLM_ORDER: list[str] = []
_FACULTY_LLM_COOLDOWN: dict[tuple[str, str], float] = {}

GROQ_FACULTY_FALLBACK_MODELS: tuple[str, ...] = (
    "openai/gpt-oss-20b",
    "qwen/qwen3.8-27b",
    "openai/gpt-oss-120b",
)


def _faculty_llm_cache_key(text: str) -> str:
    return hashlib.sha256(text[:8000].encode("utf-8")).hexdigest()


def clear_faculty_llm_cooldowns() -> None:
    _FACULTY_LLM_COOLDOWN.clear()


def clear_faculty_llm_cache() -> None:
    _FACULTY_LLM_CACHE.clear()
    _FACULTY_LLM_ORDER.clear()
    clear_faculty_llm_cooldowns()


def _faculty_llm_cache_get(key: str) -> dict | None:
    hit = _FACULTY_LLM_CACHE.get(key)
    if hit is not None:
        try:
            _FACULTY_LLM_ORDER.remove(key)
        except ValueError:
            pass
        _FACULTY_LLM_ORDER.append(key)
    return hit


def _faculty_llm_cache_set(key: str, value: dict) -> None:
    from app.core.config import get_settings as _gs2

    try:
        max_size = 256
        _ = _gs2()
    except Exception:
        pass
    if key in _FACULTY_LLM_CACHE:
        try:
            _FACULTY_LLM_ORDER.remove(key)
        except ValueError:
            pass
    _FACULTY_LLM_CACHE[key] = value
    _FACULTY_LLM_ORDER.append(key)
    while len(_FACULTY_LLM_ORDER) > 256:
        oldest = _FACULTY_LLM_ORDER.pop(0)
        _FACULTY_LLM_CACHE.pop(oldest, None)


# Pydantic validation for strict enum rerank (T6)
try:
    from pydantic import BaseModel, field_validator

    class FacultyLLMResult(BaseModel):
        faculty: str
        axis: str
        llm_score: float
        reasons: list[str]

        @field_validator("faculty")
        @classmethod
        def _valid_faculty(cls, v: str) -> str:
            if v not in FACULTY_ENUM:
                raise ValueError(f"faculty must be one of {FACULTY_ENUM}")
            return v

        @field_validator("axis")
        @classmethod
        def _valid_axis(cls, v: str) -> str:
            if v not in AXIS_ENUM:
                raise ValueError(f"axis must be one of {AXIS_ENUM}")
            return v

        @field_validator("reasons", mode="before")
        @classmethod
        def _coerce_reasons(cls, v: Any) -> list[str]:
            if v is None:
                return []
            if isinstance(v, str):
                cleaned = v.strip()
                return [cleaned] if cleaned else []
            if isinstance(v, list):
                return [str(item).strip() for item in v if str(item).strip()]
            return [str(v).strip()]

        @field_validator("llm_score")
        @classmethod
        def _valid_score(cls, v: float) -> float:
            fv = float(v)
            if not 0 <= fv <= 1:
                raise ValueError("llm_score must be 0..1")
            return round(fv, 4)

except Exception:  # pragma: no cover
    FacultyLLMResult = None  # type: ignore


def _parse_json_content(content: Any) -> dict | None:
    if isinstance(content, dict):
        return content
    if isinstance(content, str):
        try:
            parsed = json.loads(content)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            start = content.find("{")
            if start >= 0:
                try:
                    parsed, _ = json.JSONDecoder().raw_decode(content[start:])
                    if isinstance(parsed, dict):
                        return parsed
                except json.JSONDecodeError:
                    pass
    return None


async def _call_faculty_llm(text: str) -> dict | None:
    import httpx
    from app.core.ai_gateway import resolve_gemini_api_key

    settings = get_settings()
    endpoints: list[tuple[str, str, str]] = []
    gemini_key = resolve_gemini_api_key(settings)
    if gemini_key:
        endpoints.append((settings.gemini_api_base, gemini_key, "gemini-3.5-flash-lite"))
    provider = effective_llm_provider(settings.llm_provider)
    if provider != "local" and settings.llm_api_key:
        primary_model = settings.chat_model or settings.llm_model
        seen_models: set[str] = set()
        candidate_models = [primary_model]
        if provider == "groq":
            candidate_models.extend(GROQ_FACULTY_FALLBACK_MODELS)
        for m in candidate_models:
            if m and m not in seen_models:
                seen_models.add(m)
                endpoints.append((settings.llm_api_base, settings.llm_api_key, m))
    if not endpoints:
        return None

    allowed_faculties = ", ".join(sorted(FACULTY_ENUM))
    allowed_axes = ", ".join(sorted(AXIS_ENUM))
    system_prompt = (
        "Eres un clasificador estricto de convocatorias para la Institucion Universitaria Colegio Mayor de Antioquia (Colmayor). "
        "Catalogo de facultades (enum cerrado): "
        "F1 = Facultad de Administracion (turismo, gastronomia, hoteleria, ingenieria comercial, pymes, finanzas, mercadeo, emprendimiento). "
        "F2 = Facultad de Arquitectura e Ingenieria (arquitectura, construcciones civiles, ingenieria ambiental, catastro, SIG, PBOT, energia, habitat sostenible). "
        "F3 = Facultad de Ciencias de la Salud (bacteriologia, microbiologia clinica, biotecnologia, biociencias, salud publica, epidemiologia, SST, nutricion, bioinsumos). "
        "F4 = Facultad de Ciencias Sociales y Educacion (planeacion y desarrollo social, educacion superior, comunicacion, politicas publicas, gestion comunitaria, territorio, inclusion, innovacion social). "
        f"Facultades permitidas (enum cerrado): {allowed_faculties}. "
        f"Ejes permitidos (enum cerrado): {allowed_axes}. "
        "Regla de puntuacion: convocatorias academicas, cientificas, de investigacion (NIH, Grants.gov, Horizon, MinCiencias, fundaciones, ONG), salud, educacion, movilidad, extension o innovacion afines a F1-F4 deben recibir llm_score entre 0.70 y 0.95 (o 0.55-0.69 si son transversales). "
        "Regla critica de filtrado: asigna llm_score <= 0.20 UNICAMENTE a licitaciones comerciales puras (publicidad, suministros, mantenimiento de obras/equipos, transporte, contratacion exclusiva para empresas sin componente universitario/I+D+i) o temas totalmente ajenos (astronomia, armamento). "
        "Devuelve EXCLUSIVAMENTE JSON valido con claves: faculty, axis, llm_score (0..1), reasons (arreglo JSON de 1 a 2 strings cortos). "
        f"prompt_version={PROMPT_VERSION} strict-enum-v6"
    )
    client = await http_client()
    for api_base, api_key, model_name in endpoints:
        cooldown_key = (api_base, model_name)
        if _FACULTY_LLM_COOLDOWN.get(cooldown_key, 0.0) > time.monotonic():
            continue
        use_json_format = True
        for attempt in range(1, 3):
            payload: dict[str, Any] = {
                "model": model_name,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": text[:1800]},
                ],
                "temperature": 0.1,
                "max_tokens": 256,
            }
            if use_json_format:
                payload["response_format"] = {"type": "json_object"}
            try:
                response = await client.post(
                    f"{api_base.rstrip('/')}/chat/completions",
                    headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                    json=payload,
                    timeout=settings.llm_timeout_seconds,
                )
            except httpx.HTTPError:
                break
            status_code = getattr(response, "status_code", None)
            try:
                body_lower = (getattr(response, "text", "") or "").lower()
            except Exception:
                body_lower = ""
            if status_code == 400 and use_json_format and "response_format" in body_lower and attempt == 1:
                use_json_format = False
                continue
            if status_code == 429:
                if any(
                    marker in body_lower
                    for marker in ("quota", "tokens per day", "tpd", "exceeded your current quota")
                ):
                    _FACULTY_LLM_COOLDOWN[cooldown_key] = time.monotonic() + 600.0
                    break
                if attempt == 1:
                    retry_after = response.headers.get("retry-after")
                    try:
                        delay = float(retry_after) if retry_after else 2.0
                    except ValueError:
                        delay = 2.0
                    await asyncio.sleep(max(0.5, min(delay, 5.0)))
                    continue
                _FACULTY_LLM_COOLDOWN[cooldown_key] = time.monotonic() + 60.0
                break
            try:
                response.raise_for_status()
            except httpx.HTTPError:
                break
            data = response.json()
            content = (((data.get("choices") or [{}])[0]).get("message") or {}).get("content")
            parsed = _parse_json_content(content)
            if parsed is not None:
                return parsed
            break
    return None


async def classify_faculty_llm(text: str) -> dict | None:
    """Classify opportunity text into faculty/axis with strict enum validation and LRU cache."""
    if not text or not text.strip():
        return None
    key = _faculty_llm_cache_key(text)
    cached = _faculty_llm_cache_get(key)
    if cached is not None:
        return cached
    raw = await _call_faculty_llm(text)
    if raw is None:
        return None
    # Validate strict enum
    if FacultyLLMResult is not None:
        try:
            validated = FacultyLLMResult.model_validate(raw)
            result = validated.model_dump()
        except ValidationError:
            return None
    else:
        # Fallback manual validation
        if raw.get("faculty") not in FACULTY_ENUM or raw.get("axis") not in AXIS_ENUM:
            return None
        result = raw
    _faculty_llm_cache_set(key, result)
    return result


def compose_embedding_text(
    title: str,
    summary: str,
    raw_text: str,
    categories: list[str] | None = None,
    topics: list[str] | None = None,
) -> str:
    parts = [title, summary, raw_text]
    if categories:
        parts.append("Categories: " + ", ".join(categories))
    if topics:
        parts.append("Topics: " + ", ".join(topics))
    return "\n".join(part for part in parts if part).strip()
