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
from app.models import Faculty, FacultyProfile, InstitutionalAxis, Opportunity, OpportunityAxisMatch, OpportunityEmbedding

logger = structlog.get_logger(__name__)


def _opportunity_text(opportunity: Opportunity) -> str:
    parts = [opportunity.title or "", opportunity.entity or "", opportunity.summary or "", opportunity.description or "", opportunity.raw_text or ""]
    if opportunity.categories:
        parts.append(" ".join(opportunity.categories))
    if opportunity.topics:
        parts.append(" ".join(opportunity.topics))
    return "\n".join(p for p in parts if p)


async def match_opportunity(db: Session, opportunity_id: str) -> list[OpportunityAxisMatch]:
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
    profiles = list(db.scalars(select(FacultyProfile)))
    if not profiles:
        return []
    faculty_key_by_id = {f.id: f.key for f in db.scalars(select(Faculty))}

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

    # P2 LLM rerank gating: only if candidates exist and flag enabled
    llm_result: dict | None = None
    if candidates and getattr(settings, "llm_classification_enabled", False):
        try:
            llm_result = await ai_core.classify_faculty_llm(text)
        except Exception:
            llm_result = None
        if not isinstance(llm_result, dict) or llm_result.get("faculty") not in ai_core.FACULTY_ENUM:
            llm_result = None

    results: list[OpportunityAxisMatch] = []
    for profile, score, thr in candidates:
        fac_key = faculty_key_by_id.get(profile.faculty_id, "")
        llm_score: float | None = None
        extra_reasons: list[str] = []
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
            else:
                llm_score = None
                final = score
                if score < max(thr, 0.55):
                    continue
        else:
            final = score

        if final < thr:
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
