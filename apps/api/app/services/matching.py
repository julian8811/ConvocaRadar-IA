"""Hybrid faculty matching: P1 cosine gating + P2 LLM rerank (T6)."""
from __future__ import annotations

import hashlib

import structlog
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import ai as ai_core
from app.core.ai import cosine_similarity
from app.core.ai_gateway import embed_texts
from app.core.config import get_settings
from app.models import (
    Faculty,
    FacultyProfile,
    InstitutionalAxis,
    Opportunity,
    OpportunityAxisMatch,
    OpportunityEmbedding,
    Source,
)

logger = structlog.get_logger(__name__)

_COMMERCIAL_PROCUREMENT_SOURCES = {
    "ted — tenders electronic daily",
    "ungm notices",
    "world bank procurement notices",
}
_COMMERCIAL_TENDER_MARKERS = (
    "public tender",
    "supply contract",
    "request for quotation",
    "invitation to bid",
    "licitacion publica",
)
_ACADEMIC_GRANT_MARKERS = (
    "university",
    "universidad",
    "fellowship",
    "scholarship",
    "beca",
    "academic",
    "research grant",
    "investigacion cientifica",
    "i+d",
    "clinical trial",
)


def _is_commercial_procurement(opp: Opportunity, source_name: str | None) -> bool:
    """Return True for commercial procurement tenders lacking academic/R&D signals."""
    text = f"{opp.title or ''} {opp.summary or ''} {opp.description or ''} {opp.raw_text or ''}".lower()
    if any(marker in text for marker in _ACADEMIC_GRANT_MARKERS):
        return False
    if source_name and source_name.strip().lower() in _COMMERCIAL_PROCUREMENT_SOURCES:
        return True
    categories = [str(c).strip().lower() for c in (opp.categories or []) if c]
    if "procurement" in categories:
        return True
    return any(marker in text for marker in _COMMERCIAL_TENDER_MARKERS)


def _opportunity_text(opportunity: Opportunity) -> str:
    parts = [opportunity.title or "", opportunity.entity or "", opportunity.summary or "", opportunity.description or "", opportunity.raw_text or ""]
    if opportunity.categories:
        parts.append(" ".join(opportunity.categories))
    if opportunity.topics:
        parts.append(" ".join(opportunity.topics))
    return "\n".join(p for p in parts if p)


async def match_opportunity(
    db: Session,
    opportunity_id: str,
    *,
    skip_llm: bool = False,
) -> list[OpportunityAxisMatch]:
    settings = get_settings()
    if not settings.faculty_match_enabled:
        return []

    opp = db.get(Opportunity, opportunity_id)
    if not opp:
        return []

    org_id = opp.organization_id
    # opportunity must be visible - but for matching we still need org context
    # If opportunity has no org, match for all orgs? For now use its org or create generic
    # We match per opportunity's organization; if None, skip
    if not org_id:
        # Fallback: find any org to scope? Skip if no org - use first org? For test, opp has org
        # Try to find local org
        from app.models import Organization
        org = db.scalar(select(Organization).limit(1))
        if not org:
            return []
        org_id = org.id

    # Load profiles and faculty keys (F1..F4 <-> UUID lookup for overrides and LLM rerank)
    profiles = list(
        db.scalars(select(FacultyProfile).where(FacultyProfile.organization_id == org_id))
    )
    if not profiles:
        return []
    faculty_key_by_id = {
        f.id: f.key
        for f in db.scalars(select(Faculty).where(Faculty.organization_id == org_id))
    }

    # Build opportunity embedding
    text = _opportunity_text(opp)
    # Try to reuse existing opportunity embedding if available
    existing_emb = db.scalar(select(OpportunityEmbedding).where(OpportunityEmbedding.opportunity_id == opp.id))
    if existing_emb is not None and existing_emb.embedding is not None and len(existing_emb.embedding) > 0:
        opp_vec = list(existing_emb.embedding)
    else:
        opp_vec = (await embed_texts([text], organization_id=org_id)).vectors[0]

    threshold_global = settings.axis_match_threshold
    faculty_overrides = getattr(settings, "faculty_threshold_map", {})

    # Collect gated candidates (P1)
    candidates: list[tuple[FacultyProfile, float, float]] = []
    for profile in profiles:
        if not profile.embedding:
            continue
        score = cosine_similarity(opp_vec, list(profile.embedding))
        fac_key = faculty_key_by_id.get(profile.faculty_id, "")
        # per-faculty override (key or UUID) > profile.threshold > global
        if fac_key in faculty_overrides:
            thr = faculty_overrides[fac_key]
        elif profile.faculty_id in faculty_overrides:
            thr = faculty_overrides[profile.faculty_id]
        else:
            thr = profile.threshold if profile.threshold is not None else threshold_global
        if score < thr:
            continue
        candidates.append((profile, score, thr))

    # Enforce one winning axis per faculty (matches uq_org_opp_faculty)
    best_by_faculty: dict[str, tuple[FacultyProfile, float, float]] = {}
    for profile, score, thr in candidates:
        prev = best_by_faculty.get(profile.faculty_id)
        if prev is None or (score, profile.axis_id) > (prev[1], prev[0].axis_id):
            best_by_faculty[profile.faculty_id] = (profile, score, thr)
    candidates = list(best_by_faculty.values())

    # P2 LLM rerank gating: only if candidates exist, skip_llm is False, and flag enabled
    llm_result: dict | None = None
    if candidates and not skip_llm and getattr(settings, "llm_classification_enabled", False):
        try:
            llm_result = await ai_core.classify_faculty_llm(text)
        except Exception:
            llm_result = None
        if not isinstance(llm_result, dict) or llm_result.get("faculty") not in ai_core.FACULTY_ENUM:
            llm_result = None

    if candidates and llm_result is None:
        source_name = db.scalar(select(Source.name).where(Source.id == opp.source_id)) if opp.source_id else None
        if _is_commercial_procurement(opp, source_name):
            logger.info("faculty_match_skipped_commercial_procurement", opportunity_id=opp.id, source=source_name)
            return []

    results: list[OpportunityAxisMatch] = []
    for profile, score, thr in candidates:
        fac_key = faculty_key_by_id.get(profile.faculty_id, "")
        llm_score: float | None = None
        extra_reasons: list[str] = []
        effective_thr = thr
        if llm_result is not None:
            llm_fac = llm_result.get("faculty")
            raw_llm_score = float(llm_result["llm_score"])
            if raw_llm_score < 0.40:
                # Low overall institutional fit (e.g. commercial procurement): penalize candidate
                llm_score = raw_llm_score
                extra_reasons = list(llm_result.get("reasons") or [])
                final = round(0.5 * score + 0.5 * llm_score, 4)
            elif llm_fac in {profile.faculty_id, fac_key}:
                llm_score = raw_llm_score
                extra_reasons = list(llm_result.get("reasons") or [])
                final = round(0.5 * score + 0.5 * llm_score, 4)
                if raw_llm_score >= 0.45:
                    effective_thr = min(thr, 0.48)
            else:
                llm_score = None
                final = score
                if score < max(thr, 0.53):
                    continue
        else:
            final = score

        if final < effective_thr:
            continue

        reasons = [f"cosine {score:.3f} >= threshold {thr:.2f} for axis {profile.axis_id}"]
        if llm_score is not None:
            reasons.append(f"llm {llm_score:.3f} for faculty {profile.faculty_id}")
            reasons.extend(extra_reasons)

        existing = db.scalar(
            select(OpportunityAxisMatch).where(
                OpportunityAxisMatch.organization_id == org_id,
                OpportunityAxisMatch.opportunity_id == opp.id,
                OpportunityAxisMatch.faculty_id == profile.faculty_id,
            )
        )
        if existing:
            if existing.verified_by:
                existing.embedding_score = score
                results.append(existing)
                continue
            existing.embedding_score = score
            existing.llm_score = llm_score
            existing.final_score = final
            existing.reasons = reasons
            existing.axis_id = profile.axis_id
            results.append(existing)
        else:
            obj = OpportunityAxisMatch(
                organization_id=org_id,
                opportunity_id=opp.id,
                faculty_id=profile.faculty_id,
                axis_id=profile.axis_id,
                embedding_score=score,
                llm_score=llm_score,
                final_score=final,
                reasons=reasons,
            )
            db.add(obj)
            results.append(obj)

    db.flush()
    # Metrics: try to record
    try:
        from app.core.metrics import record_match

        for r in results:
            record_match(r.final_score, r.llm_score is not None)
    except Exception:
        pass
    logger.info(
        "faculty_match_completed",
        opportunity_id=opp.id,
        matches=len(results),
        llm_enabled=getattr(settings, "llm_classification_enabled", False),
        llm_hit=llm_result is not None,
    )
    return results


async def match_batch(db: Session, opportunity_ids: list[str]) -> dict:
    total = 0
    for oid in opportunity_ids:
        matches = await match_opportunity(db, oid)
        total += len(matches)
    db.commit()
    return {"processed": len(opportunity_ids), "matches": total}
