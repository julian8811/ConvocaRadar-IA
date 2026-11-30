#!/usr/bin/env python3
"""Hybrid algorithmic + LLM enrichment to bring 100% of active report opportunities
to clean, legible Spanish with real extracted metadata (zero fabricated dates/amounts).

Usage:
  python apps/api/scripts/enrich_report_spanish_hybrid.py --phase1
  python apps/api/scripts/enrich_report_spanish_hybrid.py --phase2 --limit 6
  python apps/api/scripts/enrich_report_spanish_hybrid.py --all
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
import unicodedata
from datetime import UTC, datetime
from html import unescape
from pathlib import Path
from typing import Any

import httpx
from selectolax.lexbor import LexborHTMLParser as HTMLParser
from sqlalchemy import event, select

# Ensure app is importable and .env is resolved when executed from any cwd
import os
_API_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_API_ROOT))
os.chdir(_API_ROOT)

from app.connectors.common import extract_dates
from app.core.config import get_settings
from app.core.sectors import SECTOR_TAXONOMY_V1, classify_by_rules
from app.core.text import repair_mojibake
from app.db.session import SessionLocal, engine
from app.models import Opportunity, OpportunityStatus, Report, Source
from app.services.opportunity import _parse_funding_amount
from app.services.search import build_opportunity_query

DEFAULT_REPORT_ID = "c5f6edfe-428f-4cb7-b863-0d49ec7e1445"

GROQ_MODELS: tuple[dict[str, Any], ...] = (
    {"id": "openai/gpt-oss-120b", "tpm": 8000, "json_mode": True},
    {"id": "openai/gpt-oss-20b", "tpm": 8000, "json_mode": True},
    {"id": "qwen/qwen3.8-27b", "tpm": 8000, "json_mode": True},
)

NON_CALL_TITLE_RE = re.compile(
    r"^(\d+\s+(ways|steps|tips|examples|reasons|things|mistakes|pooled)\b|"
    r"how\s+to\b|why\s+|guide\s+to\b|what\s+is\b|"
    r"\d+\.\s+(?:c[oó]mo|how|[¿?]puede|can|could)\b)",
    re.IGNORECASE,
)
NON_CALL_URL_RE = re.compile(
    r"(?:/article-contributions/|/how-to-write-a-proposal/|/how-to-find-donors|"
    r"/which-grants-can-a-)",
    re.IGNORECASE,
)

EN_SIGNAL_RE = re.compile(
    r"\b(the|and|for|with|from|that|this|funding|grant|grants|call|proposal|proposals|"
    r"applications|research|projects|support|deadline|open|award|awards|eligible|"
    r"eligibility|applicants|program|programme|opportunities|opportunity|provides|"
    r"supports|seeks|aims|will|have|been|through|within|researchers|fellowship|"
    r"scholarship|innovation|sustainable|development|submission|guidelines)\b",
    re.IGNORECASE,
)
PT_SIGNAL_RE = re.compile(
    r"\b(com|uma|pelos|pelas|bolsas|pesquisa|apoio|chamada|edital|"
    r"propostas|inscricoes|inscrições|fomento|desenvolvimento|projetos|através|"
    r"saúde|educação|ciência|tecnologia|até|milhões|reais|pesquisadores|submissão|"
    r"bolsista|atuará|graduação|instituição|estudo|vagas)\b",
    re.IGNORECASE,
)
ES_SIGNAL_RE = re.compile(
    r"\b(para|con|los|las|una|del|por|sobre|convocatoria|convocatorias|proyecto|"
    r"proyectos|investigación|investigacion|financiación|financiacion|apoyo|"
    r"desarrollo|programa|becas|beca|subvención|subvencion|entidades|instituciones|"
    r"postulación|postulacion|dirigida|objetivo|financiar|fortalecer|fomentar|"
    r"mediante|través|hasta|cierre|apertura|fondos|recursos|licitación|licitacion)\b",
    re.IGNORECASE,
)
BOILERPLATE_SUMMARY_RE = re.compile(
    r"(skip to main content|sign in to simpler\.grants\.gov|utiliza login\.gov|"
    r"forgotten password\?|navigation menus forecast opportunities|"
    r"in[íi]cio oportunidades abertas|jump into the main content|"
    r"help center opens new tab|resumen pendiente de contenido suficiente|"
    r"convocatoria publicada por |no contiene detalles adicionales|"
    r"^prize:\s*\$)",
    re.IGNORECASE,
)
NON_ES_EU_RE = re.compile(
    r"(?:\b(?:Poland|France|Latvia|Romania|Slovakia|Croatia|Germany|Czechia|Hungary|Lithuania|"
    r"Greece|Italy|Ireland|Belgium|Netherlands|Denmark|Finland|Sweden|Norway|Bulgaria|"
    r"prestations|relatif|usługa|usługi|opracowanie|studiu|fezabilitate|sabiedriskās|publicitātes|"
    r"zagranicznego|wyjazdu|zaproszenie|doświadczenia|wiedzy|zaprojektowanie|vykonanie|nabava|usluge|"
    r"Chamada|Bolsa de Doutorado)\b"
    r"|[ąćęłńśźżāčēģīķļņšūžăâîșțΑ-Ωα-ωА-Яа-я]|–\s*[A-Z][a-z]+\s+services\b)",
    re.IGNORECASE,
)
DISCLAIMER_SENTENCE_RE = re.compile(
    r"\s*(?:Sin embargo,?\s*)?No se (?:proporcionan|especifican|detallan|incluyen) detalles[^.]*\.?",
    re.IGNORECASE,
)
NOISY_TEXT_RE = BOILERPLATE_SUMMARY_RE

ZERO_AMOUNT_RE = re.compile(r"^\s*(?:USD|EUR|COP|GBP|BRL|MXN|\$|€|£)?\s*0(?:[.,]0+)?\s*$", re.IGNORECASE)
POSITIVE_MONEY_RE = re.compile(
    r"(?:(?:\b(?:USD|EUR|COP|GBP|BRL|MXN|AUD|CAD|CHF|NOK|SEK|PLN|RMB|CNY)\b|US\$|R\$|€|£|\$)\s*"
    r"\d[\d.,]*(?:\s*(?:million|millones|milhões|billion|mil\s+millones|mil|k|m))?"
    r"|\d[\d.,]*\s*(?:million|millones|milhões|billion|EUR|USD|COP|GBP|BRL)\b)",
    re.IGNORECASE,
)
OPEN_LABEL_DATE_RE = re.compile(
    r"(?:open(?:ing|s|ed)?\s*(?:date)?|posted\s*(?:date)?|publish(?:ed|cation)?\s*(?:date)?|"
    r"apertura|publicaci[oó]n|abierta\s+desde|inicio\s+de\s+inscripciones)\s*[:\-–]?\s*"
    r"([A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4}|\d{4}-\d{2}-\d{2}|\d{1,2}[/-]\d{1,2}[/-]\d{4})",
    re.IGNORECASE,
)
CLOSE_LABEL_DATE_RE = re.compile(
    r"(?:clos(?:ing|es|ed)\s*(?:date)?|deadline|due\s*date|cierre|fecha\s+l[ií]mite|"
    r"inscri[çc][õo]es\s+at[eé]|postulaci[oó]n\s+hasta)\s*[:\-–]?\s*"
    r"([A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4}|\d{4}-\d{2}-\d{2}|\d{1,2}[/-]\d{1,2}[/-]\d{4})",
    re.IGNORECASE,
)

MONTHS_MAP: dict[str, int] = {
    "jan": 1, "january": 1, "ene": 1, "enero": 1, "janeiro": 1,
    "feb": 2, "february": 2, "febrero": 2, "fevereiro": 2,
    "mar": 3, "march": 3, "marzo": 3, "marco": 3, "março": 3,
    "apr": 4, "april": 4, "abr": 4, "abril": 4,
    "may": 5, "mayo": 5, "maio": 5,
    "jun": 6, "june": 6, "junio": 6, "junho": 6,
    "jul": 7, "july": 7, "julio": 7, "julho": 7,
    "aug": 8, "august": 8, "ago": 8, "agosto": 8,
    "sep": 9, "sept": 9, "september": 9, "septiembre": 9, "setembro": 9,
    "oct": 10, "october": 10, "octubre": 10, "outubro": 10,
    "nov": 11, "november": 11, "noviembre": 11, "novembro": 11,
    "dec": 12, "december": 12, "dic": 12, "diciembre": 12, "dezembro": 12,
}


def clean_str(val: str | None) -> str:
    if not val:
        return ""
    s = repair_mojibake(unescape(str(val)))
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _parse_date_token(token: str) -> datetime | None:
    t = clean_str(token).replace(",", " ")
    t = re.sub(r"\s+", " ", t).strip()
    if not t:
        return None
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%d-%m-%Y", "%m-%d-%Y"):
        try:
            dt = datetime.strptime(t, fmt)
            if 2024 <= dt.year <= 2030:
                return dt
        except ValueError:
            pass
    m = re.match(r"^([A-Za-zçÇáéíóúÁÉÍÓÚ]+)\s+(\d{1,2})\s+(\d{4})$", t)
    if m:
        mon = MONTHS_MAP.get(m.group(1).lower())
        if mon:
            try:
                dt = datetime(int(m.group(3)), mon, int(m.group(2)))
                if 2024 <= dt.year <= 2030:
                    return dt
            except ValueError:
                pass
    return None


def _parse_iso_date(val: Any) -> datetime | None:
    if not val or not isinstance(val, str):
        return None
    m = re.match(r"^\s*(\d{4})-(\d{2})-(\d{2})", val.strip())
    if not m:
        return None
    try:
        dt = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if 2024 <= dt.year <= 2030:
            return dt
    except ValueError:
        return None
    return None


def strip_source_boilerplate(text: str, source_key: str = "") -> str:
    """Remove login/nav/RSC boilerplate from scraped raw_text or description."""
    if not text:
        return ""
    s = repair_mojibake(unescape(text))
    s = re.sub(r"<style[\s\S]*?</style>", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"<script[\s\S]*?</script>", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"<[^>]+>", " ", s)

    # Next.js RSC tail dump
    s = re.sub(r",null,\{[\s\S]*$", " ", s)
    s = re.sub(r'\{"className":[\s\S]*$', " ", s)
    s = re.sub(r'\\?"children\\?":[\s\S]*$', " ", s)

    # Simpler.Grants header / Login.gov block
    if "simpler.grants.gov" in s.lower() or "login.gov" in s.lower():
        for marker in (
            r"You'll be redirected back here to continue your work\.",
            r"You do not need a separate username or password for this site\.",
            r"You don't need a separate username or password for this site\.",
            r"Sign in to Simpler\.Grants\.gov",
        ):
            m = re.search(marker, s, flags=re.IGNORECASE)
            if m:
                s = s[m.end() :]

    # UNGM top bar + language switcher + trailing seminars
    if "ungm" in source_key or "jump into the main content" in s.lower() or "help center opens new tab" in s.lower():
        m = re.search(r"UN Standard Products and Services Code \(UNSPSC\)|Help Center\s+Opens new tab", s, flags=re.IGNORECASE)
        if m:
            # jump past repeated Help Center header if present
            last = list(re.finditer(r"Help Center\s+Opens new tab", s, flags=re.IGNORECASE))
            if last:
                s = s[last[-1].end() :]
        s = re.sub(r"(?:Liberia|UN)\s+Virtual Business Seminar[\s\S]*$", " ", s, flags=re.IGNORECASE)

    # FAPESP header/footer boilerplate
    if "fapesp" in source_key or "oportunidades abertas" in s.lower() or "policytext" in s.lower():
        m = re.search(r"Oportunidades encerradas|Closed opportunities", s, flags=re.IGNORECASE)
        if m:
            s = s[m.end() :]
        s = re.sub(r"(?:Scripts\._mapa|window\.dataLayer|policyText\s*:|Política de Privacidade da FAPESP)[\s\S]*$", " ", s, flags=re.IGNORECASE)

    # Generic nav lines
    s = re.sub(r"\bSkip to main content\b", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"\b(?:Opportunity status|Funders?)\s*:[^|\n]*", " ", s, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", s).strip()


def clean_amount_raw(raw: str | None) -> tuple[str | None, float | None, str | None]:
    """Normalize verbose/zero amount strings cleanly without inventing amounts."""
    s = clean_str(raw)
    if not s or ZERO_AMOUNT_RE.match(s) or s.lower() in ("none", "n/a", "—", "-", "null"):
        return None, None, None
    # Strip verbose lead-ins
    s = re.sub(r"^(?:the\s+)?(?:total\s+)?budget\s+of\s+(?:the\s+)?(?:program|call|project)\s+is\s+(?:around|approximately|up\s+to)?\s*", "Hasta ", s, flags=re.IGNORECASE)
    s = re.sub(r"^(?:the\s+)?amount\s+for\s+this\s+contract\s+package\s+is\s+", "", s, flags=re.IGNORECASE)
    s = re.sub(r"^(?:total\s+funding|maximum\s+award|award\s+ceiling)\s*[:\-]?\s*", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s*\.+$", "", s).strip()
    if ZERO_AMOUNT_RE.match(s) or not re.search(r"\d", s):
        return None, None, None
    # Localize English quantifiers
    for pat, rep in (
        (r"\bup\s+to\b", "Hasta"),
        (r"\bat[eé]\b", "Hasta"),
        (r"\bper\s+year\b", "al año"),
        (r"\bper\s+month\b", "al mes"),
        (r"\bbillion\b", "mil millones"),
        (r"\bmillions?\b", "millones"),
        (r"\bmilhões\b", "millones"),
        (r"\bthousand\b", "mil"),
    ):
        s = re.sub(pat, rep, s, flags=re.IGNORECASE)
    s = re.sub(r"\s+", " ", s).strip()
    val, cur = _parse_funding_amount(s)
    if val is not None and val <= 0:
        return None, None, None
    return s, val, cur


def build_clean_context(opp: Opportunity, source_key: str) -> str:
    """Assemble the cleanest, most informative context snippet for rules/LLM."""
    parts: list[str] = []
    for raw in (opp.description, opp.raw_text, opp.summary):
        cleaned = strip_source_boilerplate(raw or "", source_key)
        if not cleaned or NOISY_TEXT_RE.search(cleaned[:120]):
            continue
        if cleaned not in parts and len(cleaned) >= 25:
            parts.append(cleaned)
    joined = " | ".join(parts)
    if not joined:
        joined = clean_str(opp.title)
    return joined[:2200]


ES_STOP_RE = re.compile(
    r"\b(de|la|el|los|las|un|una|para|con|por|del|en|que|se|su|sus|como|sobre|entre|"
    r"convocatoria|licitación|licitacion|subvención|proyecto|proyectos|beca|becas|programa|"
    r"investigación|entidad|ofrece|busca|invita|solicita|financia|dirigida|apoyo)\b",
    re.IGNORECASE,
)


def is_clean_spanish_text(text: str, *, min_len: int = 80) -> bool:
    t = clean_str(text)
    if len(t) < min_len or NOISY_TEXT_RE.search(t) or NON_ES_EU_RE.search(t):
        return False
    if re.search(r"\d{2}\.\d{2}\.\d{4}\s*-\s*\d{2}\.\d{2}\.\d{4}$", t):
        return False
    en = len(EN_SIGNAL_RE.findall(t))
    pt = len(PT_SIGNAL_RE.findall(t))
    es = len(ES_STOP_RE.findall(t))
    if en >= 2 and en > es // 2:
        return False
    if pt >= 2:
        return False
    return es >= 3


def needs_llm_enrichment(opp: Opportunity, *, force: bool = False) -> bool:
    if force:
        return True
    title = clean_str(opp.title)
    en_t = len(EN_SIGNAL_RE.findall(title))
    pt_t = len(PT_SIGNAL_RE.findall(title))
    es_t = len(ES_SIGNAL_RE.findall(title))
    if (en_t >= 2 and en_t > es_t) or (pt_t >= 1 and pt_t >= es_t) or bool(NON_ES_EU_RE.search(title)):
        return True
    if not is_clean_spanish_text(opp.summary or "", min_len=75):
        return True
    eligs = [clean_str(x) for x in (opp.eligible_applicants or []) if clean_str(x)]
    reqs = [clean_str(x) for x in (opp.requirements or []) if clean_str(x)]
    for detail in eligs + reqs:
        en_d = len(EN_SIGNAL_RE.findall(detail))
        pt_d = len(PT_SIGNAL_RE.findall(detail))
        es_d = len(ES_SIGNAL_RE.findall(detail))
        if (en_d >= 2 and en_d > es_d) or (pt_d >= 1 and pt_d >= es_d):
            return True
    return False


def _load_target_opportunities(db, report_id: str | None) -> tuple[list[Opportunity], dict[str, Source]]:
    sources = {s.id: s for s in db.scalars(select(Source)).all()}
    report = db.get(Report, report_id) if report_id else None
    if report is None:
        report = db.scalar(select(Report).order_by(Report.created_at.desc()).limit(1))
    if report is not None:
        stmt = build_opportunity_query(report.organization_id, status=OpportunityStatus.open.value)
        opps = list(db.scalars(stmt.limit(5000)).all())
    else:
        opps = list(
            db.scalars(
                select(Opportunity).where(
                    Opportunity.status.in_([OpportunityStatus.open.value, OpportunityStatus.closing_soon.value])
                )
            ).all()
        )
    return opps, sources


async def _fetch_grants_gov_detail(client: httpx.AsyncClient, opp_id_int: int) -> dict[str, Any] | None:
    try:
        r = await client.post(
            "https://api.grants.gov/v1/api/fetchOpportunity",
            json={"opportunityId": opp_id_int},
            timeout=15,
        )
        if r.status_code != 200:
            return None
        payload = r.json()
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            return None
        syn = data.get("synopsis") or {}
        out: dict[str, Any] = {}
        desc = clean_str(syn.get("synopsisDesc"))
        if desc and len(desc) >= 40:
            out["description"] = desc[:4000]
        if data.get("opportunityTitle"):
            out["title"] = clean_str(data["opportunityTitle"])[:240]
        post_dt = _parse_date_token(str(syn.get("postingDate") or ""))
        close_dt = _parse_date_token(str(syn.get("responseDate") or ""))
        if post_dt:
            out["open_date"] = post_dt
        if close_dt:
            out["close_date"] = close_dt
        ceil_raw = syn.get("awardCeiling")
        floor_raw = syn.get("awardFloor")
        try:
            ceil_v = float(str(ceil_raw).replace(",", "")) if ceil_raw not in (None, "", "none") else 0.0
        except ValueError:
            ceil_v = 0.0
        try:
            floor_v = float(str(floor_raw).replace(",", "")) if floor_raw not in (None, "", "none") else 0.0
        except ValueError:
            floor_v = 0.0
        if ceil_v > 0 and floor_v > 0 and ceil_v != floor_v:
            out["funding_amount_raw"] = f"USD {floor_v:,.0f} - {ceil_v:,.0f}"
            out["funding_amount_value"] = ceil_v
            out["funding_amount_currency"] = "USD"
        elif ceil_v > 0:
            out["funding_amount_raw"] = f"Hasta USD {ceil_v:,.0f}"
            out["funding_amount_value"] = ceil_v
            out["funding_amount_currency"] = "USD"
        elif floor_v > 0:
            out["funding_amount_raw"] = f"Desde USD {floor_v:,.0f}"
            out["funding_amount_value"] = floor_v
            out["funding_amount_currency"] = "USD"
        apps = syn.get("applicantTypes") or []
        app_names = [clean_str(a.get("description")) for a in apps if isinstance(a, dict) and clean_str(a.get("description"))]
        if app_names:
            out["eligible_applicants"] = app_names[:4]
        return out
    except Exception:
        return None


async def _fetch_public_detail_html(client: httpx.AsyncClient, url: str, source_key: str) -> str | None:
    if not url or "ted.europa.eu" in url.lower():
        return None
    try:
        r = await client.get(url, timeout=14, follow_redirects=True)
        if r.status_code != 200 or len(r.text) < 200:
            return None
        low = r.text[:3000].lower()
        if "human verification" in low or "captcha" in low or "cf-turnstile" in low or "cloudflare" in low and "just a moment" in low:
            return None
        tree = HTMLParser(r.text)
        for tag in tree.css("script, style, nav, header, footer, aside, noscript"):
            tag.decompose()
        main = tree.css_first("main") or tree.css_first("article") or tree.css_first("body")
        raw = main.text(separator=" ") if main else r.text
        cleaned = strip_source_boilerplate(raw, source_key)
        return cleaned[:4000] if len(cleaned) >= 80 else None
    except Exception:
        return None


def _extract_fapesp_fields(cleaned_raw: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    m_close = re.search(r"Inscri[çc][õo]es\s+at[eé]\s*:\s*(\d{2}/\d{2}/\d{4})", cleaned_raw, re.IGNORECASE)
    if m_close:
        dt = _parse_date_token(m_close.group(1))
        if dt:
            out["close_date"] = dt
    # Capture core body after Área de atuação / Working area
    m_body = re.search(r"(?:Project\s+description|Descrição|Resumo|Working\s+area)\s*:\s*(.+?)(?:Inscri[çc][õo]es|Mais informa|More information|$)", cleaned_raw, re.IGNORECASE)
    if m_body and len(m_body.group(1).strip()) >= 80:
        out["description"] = m_body.group(1).strip()[:3000]
    return out


async def run_phase1(db, opps: list[Opportunity], sources: dict[str, Source], dry_run: bool = False) -> list[Opportunity]:
    print(f"\n=== PHASE 1: Algorithmic cleanup & official detail fetch ({len(opps)} rows) ===")
    archived = 0
    cleaned_count = 0
    zero_amt_cleared = 0
    dates_recovered = 0
    amts_recovered = 0
    sectors_reclassified = 0

    kept: list[Opportunity] = []
    for opp in opps:
        src = sources.get(opp.source_id or "")
        skey = (src.key if src else "") or ""
        title_c = clean_str(opp.title)
        url_c = (opp.official_url or "").strip()

        # 1. Archive blog/article noise (fundsforngos /article-contributions/ and advice guides)
        if skey == "fundsforngos" or "fundsforngos.org" in url_c.lower():
            if NON_CALL_URL_RE.search(url_c) or NON_CALL_TITLE_RE.search(title_c):
                opp.status = OpportunityStatus.archived.value
                archived += 1
                if archived <= 6:
                    print(f"  [archive blog] {title_c[:80]}")
                continue

        kept.append(opp)
        if not dry_run and opp.title != title_c and title_c:
            opp.title = title_c
            cleaned_count += 1
        if not dry_run and opp.entity:
            ent_c = clean_str(opp.entity)
            if ent_c and ent_c != opp.entity:
                opp.entity = ent_c

        # Clean funding_amount_raw
        amt_s, amt_v, amt_c = clean_amount_raw(opp.funding_amount_raw)
        if opp.funding_amount_raw and amt_s is None:
            zero_amt_cleared += 1
            if not dry_run:
                opp.funding_amount_raw = None
                opp.funding_amount_value = None
                opp.funding_amount_currency = None
        elif amt_s and not dry_run:
            opp.funding_amount_raw = amt_s
            if opp.funding_amount_value is None and amt_v is not None:
                opp.funding_amount_value = amt_v
            if not opp.funding_amount_currency and amt_c:
                opp.funding_amount_currency = amt_c

        # Parse FAPESP clean fields if helpful
        if skey == "fapesp-brasil" and opp.raw_text:
            cleaned_raw = strip_source_boilerplate(opp.raw_text, skey)
            fapesp_data = _extract_fapesp_fields(cleaned_raw)
            if not opp.close_date and fapesp_data.get("close_date") and not dry_run:
                opp.close_date = fapesp_data["close_date"]
                dates_recovered += 1
            if fapesp_data.get("description") and len(opp.description or "") < 120 and not dry_run:
                opp.description = fapesp_data["description"]

    if not dry_run:
        db.commit()

    # 2. Official detail fetches for Grants.gov & thin public pages (concurrent bounded semaphore)
    sem = asyncio.Semaphore(8)
    fetched_updates: list[tuple[Opportunity, dict[str, Any]]] = []

    async def _worker(client: httpx.AsyncClient, opp: Opportunity, skey: str) -> None:
        async with sem:
            if skey in ("grants-gov", "grants-gov-rss") or "grants.gov/search-results-detail/" in (opp.official_url or ""):
                m = re.search(r"/search-results-detail/(\d+)", opp.official_url or "")
                ext_id = opp.external_id or ""
                oid = int(m.group(1)) if m else (int(ext_id) if ext_id.isdigit() else None)
                if oid:
                    gdata = await _fetch_grants_gov_detail(client, oid)
                    if gdata:
                        fetched_updates.append((opp, gdata))
                    return
            clean_ctx = build_clean_context(opp, skey)
            if (len(clean_ctx) < 220 or skey == "simpler-grants") and opp.official_url and "ted.europa.eu" not in opp.official_url.lower():
                if skey == "simpler-grants" and len(clean_ctx) >= 350 and opp.open_date and opp.close_date:
                    return
                html_txt = await _fetch_public_detail_html(client, opp.official_url, skey)
                if html_txt and len(html_txt) > len(clean_ctx) + 40:
                    fetched_updates.append((opp, {"description": html_txt}))

    fetch_targets: list[tuple[Opportunity, str]] = []
    for opp in kept:
        src = sources.get(opp.source_id or "")
        skey = (src.key if src else "") or ""
        clean_ctx = build_clean_context(opp, skey)
        is_grants_gov = skey in ("grants-gov", "grants-gov-rss") or "grants.gov/search-results-detail/" in (opp.official_url or "")
        if is_grants_gov and (len(clean_ctx) < 250 or not opp.open_date or not opp.funding_amount_raw or not opp.eligible_applicants):
            fetch_targets.append((opp, skey))
        elif len(clean_ctx) < 200 and opp.official_url and "ted.europa.eu" not in opp.official_url.lower():
            fetch_targets.append((opp, skey))

    print(f"  Detail fetch candidates: {len(fetch_targets)}")
    if fetch_targets and not dry_run:
        async with httpx.AsyncClient(
            timeout=14,
            follow_redirects=True,
            headers={"User-Agent": "ConvocaRadar/1.0 (+https://colmayor.edu.co)"},
        ) as client:
            await asyncio.gather(*(_worker(client, o, sk) for o, sk in fetch_targets))

        for idx, (opp, upd) in enumerate(fetched_updates):
            if upd.get("description") and len(upd["description"]) > len(strip_source_boilerplate(opp.description or "", "")):
                opp.description = upd["description"]
            if not opp.open_date and upd.get("open_date"):
                opp.open_date = upd["open_date"]
                dates_recovered += 1
            if not opp.close_date and upd.get("close_date"):
                opp.close_date = upd["close_date"]
                dates_recovered += 1
            if not opp.funding_amount_raw and upd.get("funding_amount_raw"):
                opp.funding_amount_raw = upd["funding_amount_raw"]
                opp.funding_amount_value = upd.get("funding_amount_value")
                opp.funding_amount_currency = upd.get("funding_amount_currency")
                amts_recovered += 1
            if not opp.eligible_applicants and upd.get("eligible_applicants"):
                opp.eligible_applicants = upd["eligible_applicants"]
            if (idx + 1) % 25 == 0:
                db.commit()
        db.commit()

    # 3. Deterministic extraction of dates, amounts, and sector from cleaned text
    for idx, opp in enumerate(kept):
        src = sources.get(opp.source_id or "")
        skey = (src.key if src else "") or ""
        ctx = build_clean_context(opp, skey)
        if not ctx:
            continue
        if not opp.open_date:
            m_open = OPEN_LABEL_DATE_RE.search(ctx)
            if m_open:
                dt = _parse_date_token(m_open.group(1))
                if dt and (not opp.close_date or dt <= opp.close_date):
                    if not dry_run:
                        opp.open_date = dt
                    dates_recovered += 1
        if not opp.close_date:
            m_close = CLOSE_LABEL_DATE_RE.search(ctx)
            if m_close:
                dt = _parse_date_token(m_close.group(1))
                if dt:
                    if not dry_run:
                        opp.close_date = dt
                    dates_recovered += 1
            else:
                try:
                    _, d_close = extract_dates(ctx)
                    if d_close and 2024 <= d_close.year <= 2030:
                        if not dry_run:
                            opp.close_date = d_close
                        dates_recovered += 1
                except Exception:
                    pass
        if not opp.funding_amount_raw and opp.funding_amount_value is None:
            m_amt = POSITIVE_MONEY_RE.search(ctx)
            if m_amt:
                amt_s, amt_v, amt_c = clean_amount_raw(m_amt.group(0))
                if amt_s and amt_v and amt_v > 0:
                    if not dry_run:
                        opp.funding_amount_raw = amt_s
                        opp.funding_amount_value = amt_v
                        opp.funding_amount_currency = amt_c
                    amts_recovered += 1
        if not opp.sector or opp.sector == "otros":
            sec, conf = classify_by_rules(clean_str(opp.title), ctx)
            if sec and sec != "otros" and conf > 0:
                if not dry_run:
                    opp.sector = sec
                    opp.sector_confidence = conf
                    opp.sector_source = "rules"
                sectors_reclassified += 1
        if not dry_run and (idx + 1) % 50 == 0:
            db.commit()

    if not dry_run:
        db.commit()
    print(
        f"PHASE 1 DONE: kept={len(kept)} archived_blogs={archived} title_cleaned={cleaned_count} "
        f"zero_amt_cleared={zero_amt_cleared} detail_fetched={len(fetched_updates)} "
        f"dates_recovered={dates_recovered} amts_recovered={amts_recovered} sectors_reclassified={sectors_reclassified}"
    )
    return kept


def _parse_reset_seconds(raw: str | None) -> float:
    if not raw:
        return 2.0
    total = 0.0
    m_m = re.search(r"(\d+(?:\.\d+)?)m(?!s)", raw)
    m_s = re.search(r"(\d+(?:\.\d+)?)s", raw)
    m_ms = re.search(r"(\d+(?:\.\d+)?)ms", raw)
    if m_m:
        total += float(m_m.group(1)) * 60.0
    if m_s:
        total += float(m_s.group(1))
    elif m_ms:
        total += float(m_ms.group(1)) / 1000.0
    return max(total, 0.5)


def _extract_json_payload(content: str) -> dict[str, Any] | None:
    if not content:
        return None
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE | re.DOTALL).strip()
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else {"items": obj} if isinstance(obj, list) else None
    except json.JSONDecodeError:
        start = text.find("{")
        if start >= 0:
            try:
                obj, _ = json.JSONDecoder().raw_decode(text[start:])
                return obj if isinstance(obj, dict) else None
            except json.JSONDecodeError:
                pass
    return None


def _normalize_sector_es(raw: str | None) -> str:
    if not raw:
        return "otros"
    cand = clean_str(raw).lower().strip(" .:-")
    if cand in SECTOR_TAXONOMY_V1:
        return cand
    folded = "".join(c for c in unicodedata.normalize("NFKD", cand) if not unicodedata.combining(c))
    for sec in SECTOR_TAXONOMY_V1:
        sec_f = "".join(c for c in unicodedata.normalize("NFKD", sec) if not unicodedata.combining(c))
        if sec_f == folded or sec_f in folded:
            return sec
    return "otros"


_ALLAM_HEADER_RE = re.compile(
    r"^\s*(?:TITULO|TÍTULO|TITLE|RESUMEN|TEXTO|DESCRIPCI[OÓ]N|SUMMARY|"
    r"SECTOR|ELEGIBILIDAD|ELIGIBILIDAD|ELIGIBLE|REQUISITOS?|REQUIREMENTS|"
    r"PALABRAS(?:\s+CLAVE)?|KEYWORDS?)\s*[:\-]\s*(.*)$",
    re.IGNORECASE,
)


def _parse_allam_lines(content: str, item_id: str) -> dict[str, Any] | None:
    if not content:
        return None
    fields: dict[str, str] = {}
    current_key: str | None = None
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m = _ALLAM_HEADER_RE.match(line)
        if m:
            head = line.split(":", 1)[0].split("-", 1)[0].strip().lower()
            val = m.group(1).strip()
            matched_key: str | None = None
            if any(k in head for k in ("titulo", "título", "title")):
                matched_key = "title_es"
            elif any(k in head for k in ("resumen", "texto", "descrip", "summary")):
                matched_key = "summary_es"
            elif "sector" in head:
                matched_key = "sector"
            elif any(k in head for k in ("elegib", "eligib")):
                matched_key = "elig"
            elif any(k in head for k in ("requis", "require")):
                matched_key = "req"
            elif any(k in head for k in ("palabra", "keyword")):
                matched_key = "kw"
            # Only switch fields on a recognised header: an unknown one used to
            # keep the previous key and append its value to the wrong field.
            if matched_key is not None:
                current_key = matched_key
                fields[current_key] = val
        elif current_key:
            fields[current_key] = (fields.get(current_key, "") + " " + line).strip()

    sum_es = clean_str(fields.get("summary_es", "").strip("<>\"' "))
    if len(sum_es) < 55:
        return None
    title_es = clean_str(fields.get("title_es", "").strip("<>\"' "))
    elig = clean_str(fields.get("elig", "").strip("<>\"' "))
    req = clean_str(fields.get("req", "").strip("<>\"' "))
    kw_raw = clean_str(fields.get("kw", "").strip("<>\"' "))
    kws = [k.strip().lstrip("#").lower() for k in re.split(r"[,;|]+", kw_raw) if k.strip()]
    return {
        "id": item_id,
        "title_es": title_es,
        "summary_es": sum_es,
        "sector": _normalize_sector_es(fields.get("sector")),
        "elig": [elig] if elig else [],
        "req": [req] if req else [],
        "kw": kws[:5],
    }


def _parse_wait_from_429(body: str, retry_after: str | None, reset_tok: str | None) -> float:
    m = re.search(r"try\s+again\s+in\s+(?:(\d+)m)?(\d+(?:\.\d+)?)s", body, re.IGNORECASE)
    if m:
        mins = float(m.group(1) or 0.0)
        secs = float(m.group(2) or 0.0)
        return mins * 60.0 + secs
    if retry_after and retry_after.replace(".", "", 1).isdigit():
        return float(retry_after)
    return _parse_reset_seconds(reset_tok)


class GroqModelRotator:
    def __init__(self, api_key: str, api_base: str) -> None:
        self.api_key = api_key
        self.api_base = api_base.rstrip("/")
        self.state: dict[str, dict[str, Any]] = {
            m["id"]: {"next_at": 0.0, "exhausted": False, "json_mode": m["json_mode"]}
            for m in GROQ_MODELS
        }
        self.allam_state: dict[str, Any] = {"next_at": 0.0, "exhausted": False}
        self.cursor = 0
        self.calls = 0

    def has_json_model_ready(self) -> bool:
        now = time.monotonic()
        return any(not st["exhausted"] and st["next_at"] <= now for st in self.state.values())

    def json_models_alive(self) -> bool:
        return any(not st["exhausted"] for st in self.state.values())

    async def enrich_one_allam(self, client: httpx.AsyncClient, item: dict[str, Any]) -> dict[str, Any] | None:
        if self.allam_state["exhausted"]:
            return None
        for _ in range(4):
            now = time.monotonic()
            wait_s = self.allam_state["next_at"] - now
            if wait_s > 0:
                if self.has_json_model_ready():
                    return None
                await asyncio.sleep(min(wait_s, 15.0))
                if self.has_json_model_ready():
                    return None
            sys_prompt = (
                "Traduce y resume convocatorias en español profesional. "
                "Responde SOLO con estas 6 líneas exactas:\n"
                "TITULO: <solo el título traducido al español, sin 'Entidad:' ni país>\n"
                "RESUMEN: <2 a 3 oraciones completas en español explicando de qué trata, qué financia o contrata y quién convoca; NUNCA escribas 'no contiene detalles adicionales'>\n"
                f"SECTOR: <uno exacto de: {', '.join(SECTOR_TAXONOMY_V1)}>\n"
                "ELEGIBILIDAD: <1 frase corta en español sobre quiénes pueden postular>\n"
                "REQUISITOS: <1 frase corta en español sobre requisitos clave o radicación oficial>\n"
                "PALABRAS: <3 a 4 palabras clave en español separadas por coma>"
            )
            user_msg = (
                f"Título original: {item.get('t', '')}\n"
                f"Entidad: {item.get('ent', '')} ({item.get('ctry', '')})\n"
                f"Descripción: {item.get('txt', '')}"
            )
            try:
                resp = await client.post(
                    f"{self.api_base}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "User-Agent": "ConvocaRadar/1.0",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": "allam-2-7b",
                        "messages": [
                            {"role": "system", "content": sys_prompt},
                            {"role": "user", "content": user_msg},
                        ],
                        "temperature": 0.15,
                        "max_tokens": 340,
                    },
                    timeout=30,
                )
            except Exception as exc:
                self.allam_state["next_at"] = time.monotonic() + 4.0
                print(f"    [LLM allam-2-7b] net error: {exc}", flush=True)
                continue

            self.calls += 1
            rem_req = resp.headers.get("x-ratelimit-remaining-requests")
            rem_tok = resp.headers.get("x-ratelimit-remaining-tokens")
            reset_tok = resp.headers.get("x-ratelimit-reset-tokens")
            retry_after = resp.headers.get("retry-after")

            if rem_req is not None and int(rem_req) <= 1:
                self.allam_state["exhausted"] = True
                print("    [LLM allam-2-7b] RPD exhausted", flush=True)
                return None

            if resp.status_code == 429:
                wait = _parse_wait_from_429(resp.text, retry_after, reset_tok)
                if wait > 1800.0:
                    self.allam_state["exhausted"] = True
                    print(f"    [LLM allam-2-7b] lockout {wait:.0f}s (>30m); disabling", flush=True)
                    return None
                cooldown = max(wait, 2.0) + 0.5
                self.allam_state["next_at"] = time.monotonic() + cooldown
                print(f"    [LLM allam-2-7b] 429 cooldown {cooldown:.1f}s", flush=True)
                continue

            if resp.status_code != 200:
                self.allam_state["next_at"] = time.monotonic() + 5.0
                print(f"    [LLM allam-2-7b] HTTP {resp.status_code}: {resp.text[:140]}", flush=True)
                continue

            if rem_tok is not None and int(rem_tok) < 700:
                self.allam_state["next_at"] = time.monotonic() + _parse_reset_seconds(reset_tok) + 0.3

            content = (((resp.json().get("choices") or [{}])[0]).get("message") or {}).get("content", "")
            parsed = _parse_allam_lines(content, str(item["id"]))
            if parsed:
                return parsed
            print("    [LLM allam-2-7b] unparseable lines, retrying", flush=True)
        return None

    def _pick_model(self) -> tuple[str | None, float]:
        now = time.monotonic()
        ids = [m["id"] for m in GROQ_MODELS]
        for offset in range(len(ids)):
            idx = (self.cursor + offset) % len(ids)
            mid = ids[idx]
            st = self.state[mid]
            if not st["exhausted"] and st["next_at"] <= now:
                self.cursor = (idx + 1) % len(ids)
                return mid, 0.0
        waits = [
            st["next_at"] - now
            for st in self.state.values()
            if not st["exhausted"]
        ]
        if not waits:
            return None, -1.0
        return None, max(min(waits), 0.5)

    async def enrich_batch(
        self, client: httpx.AsyncClient, batch_items: list[dict[str, Any]], *, allow_allam: bool = True
    ) -> list[dict[str, Any]] | None:
        system_prompt = (
            "Analista Colmayor. Responde SOLO JSON {\"items\":[...]} manteniendo orden e 'id'. "
            "En español claro y natural por ítem:\n"
            "- id\n"
            "- title_es: título fiel en español (mantén siglas: Horizon Europe, FAPESP, NIJ, UNGM, Erasmus+).\n"
            "- summary_es: 2 oraciones claras en español (130-200 chars) explicando de qué trata la convocatoria, qué financia/contrata y quién convoca. Sin boilerplate ni frases vacías.\n"
            f"- sector: uno de {list(SECTOR_TAXONOMY_V1)}.\n"
            "- elig: 1 frase corta en español sobre quiénes pueden postular.\n"
            "- req: 1 frase corta en español con requisitos o radicación oficial.\n"
            "- kw: 3-4 palabras clave temáticas en español (minúsculas).\n"
            "- open_date/close_date: 'YYYY-MM-DD' SOLO si explícita en txt, si no null.\n"
            "- funding_amount_es/funding_amount_value/funding_amount_currency: SOLO si monto positivo explícito en txt, si no null."
        )
        user_payload = json.dumps({"items": batch_items}, ensure_ascii=False)

        hard_errors = 0
        while hard_errors < 6:
            mid, wait_s = self._pick_model()
            if mid is None and wait_s < 0:
                return None
            if mid is None:
                if not self.allam_state["exhausted"]:
                    return []
                sleep_s = min(wait_s, 30.0)
                if sleep_s > 5.0:
                    print(f"    [LLM] waiting {sleep_s:.1f}s for cooldown...", flush=True)
                await asyncio.sleep(sleep_s)
                continue

            req_body: dict[str, Any] = {
                "model": mid,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_payload},
                ],
                "temperature": 0.15,
                "max_tokens": 950,
            }
            if mid.startswith("openai/gpt-oss"):
                req_body["reasoning_effort"] = "low"
            if self.state[mid]["json_mode"]:
                req_body["response_format"] = {"type": "json_object"}

            try:
                resp = await client.post(
                    f"{self.api_base}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "User-Agent": "ConvocaRadar/1.0",
                        "Content-Type": "application/json",
                    },
                    json=req_body,
                    timeout=50,
                )
            except Exception as exc:
                hard_errors += 1
                self.state[mid]["next_at"] = time.monotonic() + 4.0
                print(f"    [LLM {mid}] net error: {exc}", flush=True)
                continue

            self.calls += 1
            rem_req = resp.headers.get("x-ratelimit-remaining-requests")
            rem_tok = resp.headers.get("x-ratelimit-remaining-tokens")
            reset_tok = resp.headers.get("x-ratelimit-reset-tokens")
            retry_after = resp.headers.get("retry-after")

            if rem_req is not None and int(rem_req) <= 1:
                self.state[mid]["exhausted"] = True
                print(f"    [LLM {mid}] RPD exhausted; disabling model", flush=True)

            if resp.status_code == 429:
                wait = _parse_wait_from_429(resp.text, retry_after, reset_tok)
                if wait > 1800.0:
                    self.state[mid]["exhausted"] = True
                    print(f"    [LLM {mid}] lockout {wait:.0f}s (>30m); disabling model", flush=True)
                else:
                    cooldown = max(wait, 2.0) + 1.0
                    self.state[mid]["next_at"] = time.monotonic() + cooldown
                    print(f"    [LLM {mid}] 429 cooldown {cooldown:.1f}s (parsed {wait:.1f}s)", flush=True)
                continue

            if resp.status_code != 200:
                hard_errors += 1
                print(f"    [LLM {mid}] HTTP {resp.status_code}: {resp.text[:160]}", flush=True)
                self.state[mid]["next_at"] = time.monotonic() + 5.0
                continue

            if rem_tok is not None and int(rem_tok) < 1100:
                self.state[mid]["next_at"] = time.monotonic() + _parse_reset_seconds(reset_tok) + 0.4

            data = resp.json()
            content = (((data.get("choices") or [{}])[0]).get("message") or {}).get("content", "")
            parsed = _extract_json_payload(content)
            if not parsed or not isinstance(parsed.get("items"), list):
                hard_errors += 1
                print(f"    [LLM {mid}] unparseable JSON response, retrying on next model", flush=True)
                self.state[mid]["next_at"] = time.monotonic() + 2.0
                continue
            return parsed["items"]

        print("    [LLM] Batch skipped after 6 hard errors", flush=True)
        return []


async def run_phase2(
    db,
    opps: list[Opportunity],
    sources: dict[str, Source],
    *,
    limit: int = 0,
    batch_size: int = 6,
    force: bool = False,
) -> dict[str, int]:
    settings = get_settings()
    if not settings.llm_api_key:
        raise RuntimeError("Missing LLM_API_KEY in settings/.env")

    targets = [o for o in opps if needs_llm_enrichment(o, force=force)]
    # Prioritize non-Spanish / short / noisy summaries FIRST, then already-Spanish rows needing fields
    targets.sort(
        key=lambda o: (
            1 if (is_clean_spanish_text(o.summary or "", min_len=95) and (o.language or "").lower() == "es") else 0,
            clean_str(o.title),
        )
    )
    if limit > 0:
        targets = targets[:limit]
    print(f"\n=== PHASE 2: Batch Groq LLM Spanish Enrichment ({len(targets)} targets / {len(opps)} total) ===", flush=True)
    if not targets:
        return {"targeted": 0, "updated": 0, "remaining": 0}

    rotator = GroqModelRotator(settings.llm_api_key, settings.llm_api_base)
    updated_ids: set[str] = set()

    def _serialize_item(opp: Opportunity) -> dict[str, Any]:
        src = sources.get(opp.source_id or "")
        skey = (src.key if src else "") or ""
        return {
            "id": opp.id,
            "src": skey or clean_str(opp.entity),
            "t": clean_str(opp.title)[:160],
            "ent": clean_str(opp.entity)[:70],
            "ctry": clean_str(opp.country)[:35],
            "txt": build_clean_context(opp, skey)[:380],
        }

    def _apply_result(opp: Opportunity, res: dict[str, Any]) -> bool:
        title_es = clean_str(res.get("title_es"))
        title_es = re.sub(r"\s+Entidad:\s*.*$", "", title_es).strip()
        sum_es = clean_str(res.get("summary_es"))
        sum_es = DISCLAIMER_SENTENCE_RE.sub("", sum_es).strip()
        if not sum_es or len(sum_es) < 55 or BOILERPLATE_SUMMARY_RE.search(sum_es):
            return False
        if title_es and len(title_es) >= 6:
            opp.title = title_es[:300]
        opp.summary = sum_es[:1200]
        opp.language = "es"
        sec = clean_str(res.get("sector")).lower()
        if sec in SECTOR_TAXONOMY_V1 and (not opp.sector or opp.sector == "otros" or sec != "otros"):
            opp.sector = sec
            opp.sector_source = "llm"

        raw_elig = res.get("elig") if res.get("elig") is not None else res.get("eligible_applicants_es")
        raw_req = res.get("req") if res.get("req") is not None else res.get("requirements_es")
        raw_kw = res.get("kw") if res.get("kw") is not None else res.get("keywords_es")
        if isinstance(raw_elig, str):
            raw_elig = [raw_elig]
        if isinstance(raw_req, str):
            raw_req = [raw_req]
        eligs = [clean_str(x) for x in (raw_elig or []) if clean_str(x)]
        reqs = [clean_str(x) for x in (raw_req or []) if clean_str(x)]
        kws = [clean_str(x).lstrip("#").lower() for x in (raw_kw or []) if clean_str(x)]
        if eligs:
            opp.eligible_applicants = eligs[:3]
        if reqs:
            opp.requirements = reqs[:3]
        if kws:
            opp.topics = kws[:6]

        # Only fill NULL dates with genuine ISO dates within 2024-2030
        if not opp.open_date:
            dt_open = _parse_iso_date(res.get("open_date"))
            if dt_open and (not opp.close_date or dt_open <= opp.close_date):
                opp.open_date = dt_open
        if not opp.close_date:
            dt_close = _parse_iso_date(res.get("close_date"))
            if dt_close:
                opp.close_date = dt_close

        # Only fill missing amount when real positive numeric amount returned
        if not opp.funding_amount_raw and opp.funding_amount_value is None:
            amt_raw = clean_str(res.get("funding_amount_es"))
            val = res.get("funding_amount_value")
            cur = clean_str(res.get("funding_amount_currency")).upper() or None
            try:
                fval = float(val) if val is not None else None
            except (TypeError, ValueError):
                fval = None
            if amt_raw and fval is not None and fval > 0 and re.search(r"\d", amt_raw):
                cleaned_a, pval, pcur = clean_amount_raw(amt_raw)
                if cleaned_a:
                    opp.funding_amount_raw = cleaned_a
                    opp.funding_amount_value = pval or fval
                    opp.funding_amount_currency = cur or pcur
        return True

    async with httpx.AsyncClient() as client:
        t_start = time.monotonic()
        pending_commit = 0

        async def _process_list(work_list: list[Opportunity], label: str) -> None:
            nonlocal pending_commit
            idx = 0
            n = len(work_list)
            while idx < n:
                if rotator.has_json_model_ready():
                    chunk = work_list[idx : idx + batch_size]
                    res_items = await rotator.enrich_batch(client, [_serialize_item(o) for o in chunk])
                    if not res_items and not rotator.has_json_model_ready() and not rotator.allam_state["exhausted"]:
                        continue
                    if res_items:
                        by_id = {str(r.get("id")): r for r in res_items if isinstance(r, dict) and r.get("id")}
                        for o in chunk:
                            r = by_id.get(o.id)
                            if r and _apply_result(o, r):
                                updated_ids.add(o.id)
                        db.commit()
                        pending_commit = 0
                    idx += len(chunk)
                    elapsed = time.monotonic() - t_start
                    print(
                        f"  [{label}] {min(idx, n)}/{n} | updated={len(updated_ids)} | calls={rotator.calls} | {elapsed:.1f}s (json-batch)",
                        flush=True,
                    )
                    continue

                if not rotator.allam_state["exhausted"]:
                    o = work_list[idx]
                    res_one = await rotator.enrich_one_allam(client, _serialize_item(o))
                    if res_one is None and rotator.has_json_model_ready():
                        continue
                    if res_one and _apply_result(o, res_one):
                        updated_ids.add(o.id)
                        pending_commit += 1
                    idx += 1
                    if pending_commit >= 5 or idx >= n:
                        db.commit()
                        pending_commit = 0
                    if idx % 10 == 0 or idx >= n:
                        elapsed = time.monotonic() - t_start
                        print(
                            f"  [{label}] {min(idx, n)}/{n} | updated={len(updated_ids)} | calls={rotator.calls} | {elapsed:.1f}s (allam-1x)",
                            flush=True,
                        )
                    continue

                if rotator.json_models_alive():
                    waits = [st["next_at"] - time.monotonic() for st in rotator.state.values() if not st["exhausted"]]
                    wait_s = max(min(waits) if waits else 10.0, 1.0)
                    await asyncio.sleep(min(wait_s, 30.0))
                    continue

                print("  [STOP] All models (JSON + allam-2-7b) exhausted!", flush=True)
                break

        await _process_list(targets, "phase2")

        # Retry pass for any items still failing needs_llm_enrichment (unless limit was small smoke test)
        if limit == 0:
            still_bad = [o for o in opps if needs_llm_enrichment(o, force=False)]
            if still_bad:
                print(f"  [Retry pass] {len(still_bad)} rows still need Spanish/field polish", flush=True)
                await _process_list(still_bad, "retry")

    # Algorithmic Spanish safety net for already-Spanish items still missing elig/req/topics
    _SECTOR_ELIG_ES = {
        "investigación": ["Universidades, centros de investigación e investigadores vinculados"],
        "educación": ["Estudiantes, docentes, profesionales e instituciones educativas"],
        "salud": ["Centros de investigación en salud, instituciones clínicas y grupos académicos"],
        "ambiente": ["Organizaciones ambientales, universidades y entidades públicas o comunitarias"],
        "innovación": ["Empresas innovadoras, universidades, centros tecnológicos y emprendedores"],
        "emprendimiento": ["Emprendedores, mipymes, startups y organizaciones productivas"],
        "transferencia tecnológica": ["Universidades, centros I+D+i y empresas adoptantes de tecnología"],
        "turismo": ["Actores del sector turístico, emprendimientos locales y entidades territoriales"],
        "cultura": ["Gestores culturales, organizaciones artísticas y entidades sin ánimo de lucro"],
        "infraestructura": ["Empresas contratistas, firmas de ingeniería y consultores habilitados"],
        "otros": ["Entidades académicas, organizaciones sociales y proveedores habilitados"],
    }
    _SECTOR_REQ_ES = {
        "investigación": ["Radicar propuesta técnica, presupuesto y soportes en la plataforma oficial antes del cierre"],
        "educación": ["Completar formulario de postulación, hoja de vida y documentos académicos vigentes"],
        "salud": ["Presentar protocolo técnico, aval institucional y soportes en términos de referencia"],
        "ambiente": ["Presentar formulación del proyecto e indicadores de impacto en el portal convocante"],
        "innovación": ["Enviar ficha técnica o propuesta de innovación con cronograma y equipo responsable"],
        "emprendimiento": ["Registrar plan de negocio o propuesta de valor conforme a las bases oficiales"],
        "transferencia tecnológica": ["Acreditar madurez tecnológica y plan de transferencia o licenciamiento"],
        "turismo": ["Presentar proyecto alineado con turismo sostenible y documentación jurídica vigente"],
        "cultura": ["Adjuntar portafolio o propuesta cultural y soportes dentro del plazo establecido"],
        "infraestructura": ["Presentar oferta técnica y económica conforme al pliego o términos en el portal oficial"],
        "otros": ["Radicar postulación o propuesta completa en el enlace oficial dentro del plazo vigente"],
    }
    from app.services.export import _localize_country_es, _match_colmayor_strengths

    _ES_ELIG_CTX_RE = re.compile(
        r"([^.]{0,20}\b(?:dirigid[oa]\s+a|podr[aá]n\s+participar|quienes\s+pueden|"
        r"beneficiari[oa]s|destinatari[oa]s|p[uú]blico\s+objetivo)\b[^.]{10,180}\.)",
        re.IGNORECASE,
    )
    _ES_REQ_CTX_RE = re.compile(
        r"([^.]{0,20}\b(?:requisitos?|documentos?\s+requeridos?|postulaci[oó]n\s+en|"
        r"deber[aá]n\s+presentar|condiciones?\s+generales?)\b[^.]{10,180}\.)",
        re.IGNORECASE,
    )
    alg_filled = 0
    for o in opps:
        if not is_clean_spanish_text(o.summary or "", min_len=55):
            continue
        src = sources.get(o.source_id or "")
        skey = (src.key if src else "") or ""
        ctx = build_clean_context(o, skey)
        sec_key = o.sector if o.sector in _SECTOR_ELIG_ES else "otros"
        changed = False
        if (o.language or "").lower() != "es":
            o.language = "es"
            changed = True

        def _is_clean_es_detail(val: str) -> bool:
            if not val or len(val) < 8:
                return False
            en_d = len(EN_SIGNAL_RE.findall(val))
            pt_d = len(PT_SIGNAL_RE.findall(val))
            es_d = len(ES_SIGNAL_RE.findall(val))
            return not ((en_d >= 2 and en_d > es_d) or (pt_d >= 1 and pt_d >= es_d))

        eligs = [clean_str(x) for x in (o.eligible_applicants or []) if _is_clean_es_detail(clean_str(x))]
        reqs = [clean_str(x) for x in (o.requirements or []) if _is_clean_es_detail(clean_str(x))]
        topics = [clean_str(x).lstrip("#").lower() for x in (o.topics or []) if clean_str(x)]
        if not eligs:
            m_el = _ES_ELIG_CTX_RE.search(ctx)
            eligs = [m_el.group(1).strip()] if m_el else _SECTOR_ELIG_ES[sec_key]
            o.eligible_applicants = eligs[:2]
            changed = True
        elif len(eligs) != len(o.eligible_applicants or []):
            o.eligible_applicants = eligs[:2]
            changed = True
        if not reqs:
            m_rq = _ES_REQ_CTX_RE.search(ctx)
            reqs = [m_rq.group(1).strip()] if m_rq else _SECTOR_REQ_ES[sec_key]
            o.requirements = reqs[:2]
            changed = True
        elif len(reqs) != len(o.requirements or []):
            o.requirements = reqs[:2]
            changed = True
        if len(topics) < 2:
            _, cm_kws = _match_colmayor_strengths(o)
            ctry_es = _localize_country_es(o.country or "").lower()
            merged = list(dict.fromkeys([*topics, *cm_kws, sec_key, ctry_es]))
            o.topics = [k for k in merged if k and k != "otros"][:5] or ["convocatoria", sec_key]
            changed = True
        if not o.sector or o.sector not in SECTOR_TAXONOMY_V1:
            sec, conf = classify_by_rules(clean_str(o.title), ctx)
            o.sector = sec or "otros"
            o.sector_source = "rules"
            changed = True
        if changed:
            alg_filled += 1
    if alg_filled:
        db.commit()

    remaining = sum(1 for o in opps if needs_llm_enrichment(o, force=False))
    print(f"PHASE 2 DONE: targeted={len(targets)} updated={len(updated_ids)} alg_filled={alg_filled} remaining_needing_polish={remaining}", flush=True)
    return {"targeted": len(targets), "updated": len(updated_ids), "remaining": remaining}


def _ensure_sqlite_pragmas() -> None:
    if str(engine.url).startswith("sqlite"):
        with engine.connect() as conn:
            conn.exec_driver_sql("PRAGMA journal_mode=WAL")
            conn.exec_driver_sql("PRAGMA busy_timeout=60000")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--report-id", default=DEFAULT_REPORT_ID)
    parser.add_argument("--phase1", action="store_true")
    parser.add_argument("--phase2", action="store_true")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--batch-size", type=int, default=6)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if not (args.phase1 or args.phase2 or args.all):
        args.all = True

    _ensure_sqlite_pragmas()
    db = SessionLocal()
    try:
        opps, sources = _load_target_opportunities(db, args.report_id)
        if args.phase1 or args.all:
            opps = asyncio.run(run_phase1(db, opps, sources, dry_run=args.dry_run))
        if (args.phase2 or args.all) and not args.dry_run:
            asyncio.run(run_phase2(db, opps, sources, limit=args.limit, batch_size=args.batch_size, force=args.force))
    finally:
        db.close()


if __name__ == "__main__":
    main()
