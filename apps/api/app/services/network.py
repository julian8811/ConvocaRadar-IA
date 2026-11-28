"""Pillar 1 service: Research Groups (GrupLAC) & External Partners matching."""

from __future__ import annotations

import re
import unicodedata
from typing import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ExternalPartner, Opportunity, ResearchGroup

_STOPWORDS = {
    "para",
    "con",
    "como",
    "una",
    "uno",
    "unos",
    "unas",
    "del",
    "las",
    "los",
    "por",
    "que",
    "sus",
    "desde",
    "hacia",
    "sobre",
    "entre",
    "mediante",
    "proyecto",
    "proyectos",
    "convocatoria",
    "investigacion",
    "desarrollo",
    "innovacion",
    "colombia",
    "nacional",
    "internacional",
    "general",
    "the",
    "and",
    "for",
    "with",
}

_CATEGORY_BONUS = {
    "a1": 15.0,
    "a": 12.0,
    "b": 8.0,
    "c": 5.0,
    "reconocido": 3.0,
}


def _normalize_text(value: str | None) -> str:
    if not value:
        return ""
    decomposed = unicodedata.normalize("NFKD", value)
    ascii_str = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return ascii_str.lower()


def _tokenize(values: Iterable[str | None]) -> set[str]:
    tokens: set[str] = set()
    for val in values:
        norm = _normalize_text(val)
        for tok in re.findall(r"[a-z0-9]{3,}", norm):
            if tok not in _STOPWORDS:
                tokens.add(tok)
    return tokens


def _opportunity_token_bag(opp: Opportunity) -> tuple[set[str], str]:
    raw_chunks = [
        opp.title,
        opp.entity,
        " ".join(opp.categories or []),
        opp.summary,
        opp.description,
        " ".join(opp.topics or []),
        " ".join(opp.eligible_applicants or []),
        " ".join(opp.requirements or []),
    ]
    combined_norm = _normalize_text(" ".join(chunk for chunk in raw_chunks if chunk))
    tokens = _tokenize(raw_chunks)
    return tokens, combined_norm


def recommend_team_for_opportunity(
    db: Session,
    organization_id: str,
    opp: Opportunity,
    *,
    limit_groups: int = 5,
    limit_partners: int = 5,
) -> dict:
    """Rank active ResearchGroups and ExternalPartners against an opportunity."""
    opp_tokens, opp_text = _opportunity_token_bag(opp)

    groups = list(
        db.scalars(
            select(ResearchGroup)
            .where(
                ResearchGroup.organization_id == organization_id,
                ResearchGroup.active.is_(True),
            )
            .order_by(ResearchGroup.created_at.asc())
        )
    )

    group_matches: list[dict] = []
    for grp in groups:
        grp_tokens = _tokenize(
            [grp.name, *(grp.research_lines or []), *(grp.keywords or [])]
        )
        overlap = sorted(opp_tokens & grp_tokens)
        phrase_hits = [
            line
            for line in (*(grp.research_lines or []), *(grp.keywords or []))
            if len(line.strip()) >= 4 and _normalize_text(line) in opp_text
        ]
        denom = max(len(grp_tokens), 1)
        lexical_score = min(65.0, (len(overlap) / min(denom, 6)) * 55.0 + len(phrase_hits) * 10.0)
        cat_bonus = _CATEGORY_BONUS.get((grp.category or "").strip().lower(), 0.0)
        faculty_bonus = 20.0 if (opp.lead_faculty_id and grp.faculty_id == opp.lead_faculty_id) else 0.0
        total_score = round(min(100.0, lexical_score + cat_bonus + faculty_bonus), 1)

        if total_score <= 0 and not (opp.lead_faculty_id and grp.faculty_id == opp.lead_faculty_id):
            # Keep fallback visibility only if lexical overlap or faculty link exists, unless few groups exist
            if len(groups) > 3:
                continue

        matched_terms = list(dict.fromkeys([*phrase_hits, *overlap]))[:8]
        reasons = []
        if matched_terms:
            reasons.append(f"Afinidad temática en: {', '.join(matched_terms[:4])}")
        if faculty_bonus:
            reasons.append("Pertenece a la facultad líder sugerida")
        if grp.category:
            reasons.append(f"Categoría MinCiencias {grp.category}")
        if not reasons:
            reasons.append("Grupo institucional activo disponible para articulación")

        group_matches.append(
            {
                "group": grp,
                "score": total_score,
                "matched_terms": matched_terms,
                "rationale": ". ".join(reasons) + ".",
            }
        )

    group_matches.sort(key=lambda item: (-item["score"], item["group"].name.lower()))

    partners = list(
        db.scalars(
            select(ExternalPartner)
            .where(
                ExternalPartner.organization_id == organization_id,
                ExternalPartner.agreement_status != "inactive",
            )
            .order_by(ExternalPartner.created_at.asc())
        )
    )

    partner_matches: list[dict] = []
    wants_company = any(w in opp_text for w in ("empresa", "sector productivo", "industria", "pyme", "startup"))
    wants_intl = any(w in opp_text for w in ("internacional", "horizon", "erasmus", "bid", "europe", "global"))
    wants_gov_or_ngo = any(w in opp_text for w in ("comunidad", "territorio", "municipio", "social", "ong", "alcaldia"))

    for partner in partners:
        p_tokens = _tokenize([partner.name, partner.sector, partner.notes, *(partner.capabilities or [])])
        overlap = sorted(opp_tokens & p_tokens)
        phrase_hits = [
            cap
            for cap in (partner.capabilities or [])
            if len(cap.strip()) >= 4 and _normalize_text(cap) in opp_text
        ]
        denom = max(len(p_tokens), 1)
        score = min(65.0, (len(overlap) / min(denom, 5)) * 50.0 + len(phrase_hits) * 12.0)

        if wants_company and partner.partner_type == "company":
            score += 20.0
        if wants_intl and (partner.partner_type == "international" or _normalize_text(partner.country) != "colombia"):
            score += 20.0
        if wants_gov_or_ngo and partner.partner_type in {"ngo", "government"}:
            score += 15.0
        if partner.agreement_status == "active":
            score += 10.0
        elif partner.agreement_status == "mou":
            score += 6.0

        total_score = round(min(100.0, score), 1)
        matched_terms = list(dict.fromkeys([*phrase_hits, *overlap]))[:8]
        reasons = []
        if matched_terms:
            reasons.append(f"Capacidades alineadas: {', '.join(matched_terms[:4])}")
        if partner.agreement_status == "active":
            reasons.append("Convenio vigente")
        elif partner.agreement_status == "mou":
            reasons.append("Memorando de entendimiento (MoU)")
        if partner.partner_type:
            reasons.append(f"Tipo: {partner.partner_type} ({partner.country})")

        partner_matches.append(
            {
                "partner": partner,
                "score": total_score,
                "matched_terms": matched_terms,
                "rationale": ". ".join(reasons) + ".",
            }
        )

    partner_matches.sort(key=lambda item: (-item["score"], item["partner"].name.lower()))

    alliance_notes: list[str] = []
    if wants_company:
        alliance_notes.append("La convocatoria sugiere vinculación con sector productivo o empresa.")
    if wants_intl:
        alliance_notes.append("Se recomienda consorcio con socio internacional o co-ejecutor externo.")
    if wants_gov_or_ngo:
        alliance_notes.append("Considerar articulación territorial con entidad pública u ONG aliada.")
    if not group_matches:
        alliance_notes.append("Aún no hay grupos de investigación registrados que coincidan; agrégalos en Red y Memoria.")
    if not partner_matches:
        alliance_notes.append("Registra aliados externos en Red y Memoria para sugerir consorcios automáticamente.")

    return {
        "opportunity_id": opp.id,
        "recommended_groups": group_matches[:limit_groups],
        "recommended_partners": partner_matches[:limit_partners],
        "alliance_notes": alliance_notes,
    }
