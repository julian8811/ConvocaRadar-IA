"""Hybrid faculty matching: the LLM classifies, the cosine is only a signal.

T2 (S3/S4): with ``llm_classification_enabled`` on, every opportunity goes to
``classify_faculty_llm`` and its verdict picks the faculty; the cosine is
recorded (``embedding_score``) but is not an entry condition, because in
production the embeddings are the ``local-hash-embeddings-v2`` fallback and
their similarity is noise (S5). Matches are born ``suggested``: only a human
confirmation turns one into a classification. With the flag off the cosine gate
behaves exactly as before.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import UTC, datetime

import structlog
from sqlalchemy import and_, or_, select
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
from app.services.alerts import CONFIRMED_MATCH_STATUS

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
    parts = [
        opportunity.title or "",
        opportunity.entity or "",
        opportunity.summary or "",
        opportunity.description or "",
        opportunity.raw_text or "",
    ]
    if opportunity.categories:
        parts.append(" ".join(opportunity.categories))
    if opportunity.topics:
        parts.append(" ".join(opportunity.topics))
    return "\n".join(p for p in parts if p)


@dataclass(slots=True)
class MatchOutcome:
    """Resultado de clasificar una convocatoria, con la traza del LLM.

    ``match_opportunity`` sólo devuelve las filas; el backfill (T5) necesita
    además saber *si* se le preguntó al LLM y *si* contestó, porque ``None`` de
    ``classify_faculty_llm`` no es un veredicto: es un proveedor caído, un
    cooldown por 429 o una respuesta que no pasó la validación. Sin esa traza
    el lote no puede distinguir "el LLM dijo que no hay perfil" de "no hay
    LLM" y acabaría escribiendo matches de puro coseno.
    """

    matches: list[OpportunityAxisMatch] = field(default_factory=list)
    # ``llm_requested``: se intentó clasificar con el LLM en esta oportunidad.
    llm_requested: bool = False
    # ``llm_answered``: el LLM devolvió un veredicto válido (dict).
    llm_answered: bool = False


async def match_opportunity(
    db: Session,
    opportunity_id: str,
    *,
    skip_llm: bool = False,
) -> list[OpportunityAxisMatch]:
    """Clasifica una convocatoria y devuelve sus matches (sin la traza)."""
    outcome = await classify_opportunity(db, opportunity_id, skip_llm=skip_llm)
    return outcome.matches


async def classify_opportunity(
    db: Session,
    opportunity_id: str,
    *,
    skip_llm: bool = False,
    require_llm: bool = False,
) -> MatchOutcome:
    """Clasifica una convocatoria y devuelve las filas con la traza del LLM.

    ``require_llm=True`` (lo usa el backfill) desactiva el fallback por coseno:
    si el LLM no contestó, no se escribe ninguna fila. Las reglas por
    convocatoria son las mismas que sin el flag; sólo desaparece el camino que
    convertía el ruido del embedding en un match.
    """
    settings = get_settings()
    if not settings.faculty_match_enabled:
        return MatchOutcome()

    opp = db.get(Opportunity, opportunity_id)
    if not opp:
        return MatchOutcome()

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
            return MatchOutcome()
        org_id = org.id

    # Load profiles and faculty keys (F1..F4 <-> UUID lookup for overrides and LLM rerank)
    profiles = list(db.scalars(select(FacultyProfile)))
    if not profiles:
        return MatchOutcome()
    faculty_key_by_id = {f.id: f.key for f in db.scalars(select(Faculty))}

    # Build opportunity embedding
    text = _opportunity_text(opp)
    # Try to reuse existing opportunity embedding if available
    existing_emb = db.scalar(
        select(OpportunityEmbedding).where(OpportunityEmbedding.opportunity_id == opp.id)
    )
    if (
        existing_emb is not None
        and existing_emb.embedding is not None
        and len(existing_emb.embedding) > 0
    ):
        opp_vec = list(existing_emb.embedding)
    else:
        opp_vec = (await embed_texts([text], organization_id=org_id)).vectors[0]

    threshold_global = settings.axis_match_threshold
    faculty_overrides = getattr(settings, "faculty_threshold_map", {})
    faculty_id_by_key = {key: fid for fid, key in faculty_key_by_id.items()}

    def _threshold_for(profile: FacultyProfile) -> float:
        fac_key = faculty_key_by_id.get(profile.faculty_id, "")
        # per-faculty override (key or UUID) > profile.threshold > global
        if fac_key in faculty_overrides:
            return faculty_overrides[fac_key]
        if profile.faculty_id in faculty_overrides:
            return faculty_overrides[profile.faculty_id]
        return profile.threshold if profile.threshold is not None else threshold_global

    # Score every profile that has an embedding. The cosine is recorded as a
    # signal for every match; whether it clears a threshold only matters when the
    # LLM is off (see the gated path below).
    scored: list[tuple[FacultyProfile, float, float]] = []
    for profile in profiles:
        if not profile.embedding:
            continue
        scored.append(
            (profile, cosine_similarity(opp_vec, list(profile.embedding)), _threshold_for(profile))
        )

    # Commercial procurement is an opportunity-level policy, not a classifier
    # hint: it applies whether or not the LLM answered, and a confident LLM
    # verdict cannot rescue a tender. Evaluated first so a rejected tender never
    # spends LLM quota.
    source_name = (
        db.scalar(select(Source.name).where(Source.id == opp.source_id)) if opp.source_id else None
    )
    if _is_commercial_procurement(opp, source_name):
        logger.info(
            "faculty_match_skipped_commercial_procurement",
            opportunity_id=opp.id,
            source=source_name,
        )
        return MatchOutcome()

    # The LLM classifies every opportunity when enabled: no cosine entry gate.
    llm_enabled = not skip_llm and bool(getattr(settings, "llm_classification_enabled", False))
    llm_result: dict | None = None
    if llm_enabled:
        try:
            llm_result = await ai_core.classify_faculty_llm(text)
        except Exception:
            llm_result = None
        if not isinstance(llm_result, dict):
            llm_result = None
        else:
            raw_faculty = llm_result.get("faculty")
            # The verdict may name the faculty by enum key (F1..F4) or by UUID.
            if not isinstance(raw_faculty, str) or (
                raw_faculty not in ai_core.FACULTY_ENUM and raw_faculty not in faculty_key_by_id
            ):
                llm_result = None

    # ``assignments`` holds the matches to persist: (profile, cosine, llm_score,
    # final_score, reasons). At most one row per faculty (uq_org_opp_faculty).
    assignments: list[tuple[FacultyProfile, float, float | None, float, list[str]]] = []
    if llm_result is not None:
        raw_faculty = llm_result["faculty"]
        llm_score = float(llm_result["llm_score"])
        resolved_faculty_id = (
            raw_faculty if raw_faculty in faculty_key_by_id else faculty_id_by_key.get(raw_faculty)
        )
        # Resolve the verdict to that faculty's best-scoring axis (highest cosine
        # among its profiles, even below the gate: it only picks the axis).
        same_faculty = [entry for entry in scored if entry[0].faculty_id == resolved_faculty_id]
        winner = (
            max(same_faculty, key=lambda entry: (entry[1], entry[0].axis_id))
            if same_faculty
            else None
        )
        if winner is not None:
            profile, score, thr = winner
            faculty_label = faculty_key_by_id.get(resolved_faculty_id or "", raw_faculty)
            # final_score = 0.5 * cosine + 0.5 * llm_score: the LLM verdict decides
            # and the cosine stays half the weight as an independent signal, so the
            # number keeps the 0..1 scale the alert/search thresholds were tuned on
            # (a noisy hash embedding can lower a confident verdict, never raise it).
            final = round(0.5 * score + 0.5 * llm_score, 4)
            gate = ">=" if score >= thr else "<"
            reasons = [
                f"llm {llm_score:.3f} for faculty {faculty_label}",
                f"cosine {score:.3f} {gate} threshold {thr:.2f} for axis {profile.axis_id} (signal only)",
            ]
            llm_reasons = llm_result.get("reasons") or []
            if isinstance(llm_reasons, str):
                llm_reasons = [llm_reasons]
            reasons.extend(str(reason) for reason in llm_reasons)
            assignments.append((profile, score, llm_score, final, reasons))
        else:
            logger.info(
                "faculty_match_llm_faculty_without_profile",
                opportunity_id=opp.id,
                faculty=raw_faculty,
            )

    if not assignments and not require_llm:
        # LLM off, unavailable, or pointing at a faculty without profiles: keep the
        # historical cosine-gated behaviour untouched. ``require_llm`` skips this
        # fallback on purpose: it is the path that turns hash-embedding noise into
        # a suggested match (S5).
        best_by_faculty: dict[str, tuple[FacultyProfile, float, float]] = {}
        for profile, score, thr in scored:
            if score < thr:
                continue
            prev = best_by_faculty.get(profile.faculty_id)
            if prev is None or (score, profile.axis_id) > (prev[1], prev[0].axis_id):
                best_by_faculty[profile.faculty_id] = (profile, score, thr)
        for profile, score, thr in best_by_faculty.values():
            assignments.append(
                (
                    profile,
                    score,
                    None,
                    score,
                    [f"cosine {score:.3f} >= threshold {thr:.2f} for axis {profile.axis_id}"],
                )
            )

    results: list[OpportunityAxisMatch] = []
    for profile, score, llm_score, final, reasons in assignments:
        existing = db.scalar(
            select(OpportunityAxisMatch).where(
                OpportunityAxisMatch.organization_id == org_id,
                OpportunityAxisMatch.opportunity_id == opp.id,
                OpportunityAxisMatch.faculty_id == profile.faculty_id,
            )
        )
        if existing:
            if existing.verified_by:
                # A human decision is never overwritten: only the recorded signal moves.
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
                # Born as a suggestion: only a human confirmation (or rejection)
                # turns a row into a classification (S4).
                status="suggested",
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
        llm_enabled=llm_enabled,
        llm_hit=llm_result is not None,
    )
    return MatchOutcome(
        matches=results,
        llm_requested=llm_enabled,
        llm_answered=llm_result is not None,
    )


async def match_batch(db: Session, opportunity_ids: list[str]) -> dict:
    total = 0
    for oid in opportunity_ids:
        matches = await match_opportunity(db, oid)
        total += len(matches)
    db.commit()
    return {"processed": len(opportunity_ids), "matches": total}


# ── T5 (S2): backfill reanudable en background ──────────────────────────────
# Los 2.331 matches de producción se quedaron como ``suggested`` (L3) y el
# clasificador nuevo los re-deriva por lotes. El lote no puede degradar al gate
# por coseno: si el proveedor no contesta, escribe cero filas y se detiene.
BACKFILL_DEFAULT_LIMIT = 25
# Veredictos nulos consecutivos que se toleran antes de declarar el LLM caído.
# Con 3 se absorben fallos de validación puntuales sin escribir el lote entero
# a punta de coseno.
BACKFILL_LLM_FAILURE_LIMIT = 3
_CURSOR_SEPARATOR = "|"


def faculty_backfill_cursor(updated_at: datetime, opportunity_id: str) -> str:
    """Cursor opaco ``<updated_at>|<opportunity_id>`` de una fila ya visitada."""
    return f"{updated_at.isoformat()}{_CURSOR_SEPARATOR}{opportunity_id}"


def parse_faculty_backfill_cursor(raw: str | None) -> tuple[datetime, str] | None:
    """Reverso de ``faculty_backfill_cursor``; ``ValueError`` si no parsea."""
    if raw is None:
        return None
    stamp, _, opportunity_id = raw.strip().partition(_CURSOR_SEPARATOR)
    if not stamp or not opportunity_id:
        raise ValueError(f"invalid cursor: {raw!r}")
    try:
        parsed = datetime.fromisoformat(stamp)
    except ValueError as exc:
        raise ValueError(f"invalid cursor: {raw!r}") from exc
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(UTC).replace(tzinfo=None)
    return parsed, opportunity_id


def backfill_candidates_query(
    organization_id: str,
    *,
    limit: int = BACKFILL_DEFAULT_LIMIT,
    after: tuple[datetime, str] | None = None,
):
    """Convocatorias sin ninguna clasificación confirmada, en orden estable.

    El criterio es "no hay match ``confirmed``": o no hay fila ninguna, o todas
    son ``suggested``/``rejected``. Así el backlog heredado (2.331 filas
    ``suggested``) entra completo sin tocar lo que una persona ya decidió.

    Orden ``(updated_at, id)`` ascendente más ``after`` como cursor: un lote
    reanudable recorre el catálogo una vez, y una fila que ya se visitó no
    vuelve a la cabeza de la cola (``match_opportunity`` no toca
    ``opportunities.updated_at``, así que sin el cursor la segunda llamada
    volvería a empezar por las mismas filas y las demás se morirían de hambre).
    """
    confirmed_exists = (
        select(OpportunityAxisMatch.id)
        .where(
            OpportunityAxisMatch.opportunity_id == Opportunity.id,
            OpportunityAxisMatch.status == CONFIRMED_MATCH_STATUS,
        )
        .exists()
    )
    stmt = select(Opportunity).where(
        or_(
            Opportunity.organization_id == organization_id,
            Opportunity.organization_id.is_(None),
        ),
        ~confirmed_exists,
    )
    if after is not None:
        after_updated_at, after_id = after
        stmt = stmt.where(
            or_(
                Opportunity.updated_at > after_updated_at,
                and_(
                    Opportunity.updated_at == after_updated_at,
                    Opportunity.id > after_id,
                ),
            )
        )
    return stmt.order_by(Opportunity.updated_at.asc(), Opportunity.id.asc()).limit(limit)


async def rederive_faculty_batch(
    db: Session,
    organization_id: str,
    *,
    limit: int = BACKFILL_DEFAULT_LIMIT,
    after: tuple[datetime, str] | None = None,
) -> dict:
    """Re-deriva la clasificación por facultad de un lote del backlog (S2).

    Devuelve ``processed`` (convocatorias clasificadas), ``matched`` (las que
    produjeron al menos un match), ``skipped`` (visitadas sin match: compra
    comercial, veredicto sin perfil, texto vacío), ``llm_unavailable`` (el LLM
    dejó de contestar y el lote se detuvo), ``deferred`` (filas de la ventana
    que quedaron para la siguiente llamada) y ``cursor`` (para reanudar).

    Un veredicto nulo no escribe nada: ``require_llm=True`` apaga el fallback
    por coseno, que es exactamente el ruido que este lote viene a quitar. Tras
    ``BACKFILL_LLM_FAILURE_LIMIT`` nulos consecutivos se corta el lote en vez de
    seguir gastando cuota contra un proveedor caído o en cooldown.
    """
    window = list(db.scalars(backfill_candidates_query(organization_id, limit=limit, after=after)))
    processed = 0
    matched = 0
    skipped = 0
    match_rows = 0
    llm_misses = 0
    trailing_misses = 0
    llm_unavailable = False
    last_visited: Opportunity | None = None

    for opp in window:
        outcome = await classify_opportunity(db, opp.id, require_llm=True)
        processed += 1
        last_visited = opp
        match_rows += len(outcome.matches)
        if outcome.matches:
            matched += 1
        else:
            skipped += 1
        if outcome.llm_requested and not outcome.llm_answered:
            llm_misses += 1
            trailing_misses += 1
            if trailing_misses >= BACKFILL_LLM_FAILURE_LIMIT:
                llm_unavailable = True
                break
        else:
            # La compra comercial y el texto vacío no cuentan como caída: el
            # LLM no se llamó, así que no hay señal de proveedor.
            trailing_misses = 0

    db.flush()

    deferred = len(window) - processed
    if llm_unavailable:
        logger.warning(
            "faculty_backfill_llm_unavailable",
            organization_id=organization_id,
            processed=processed,
            deferred=deferred,
            llm_misses=llm_misses,
        )
    next_cursor: str | None = None
    if last_visited is not None and last_visited.updated_at is not None:
        next_cursor = faculty_backfill_cursor(last_visited.updated_at, last_visited.id)
    elif after is not None:
        # Nada se visitó (ventana vacía): conservar el cursor recibido para que
        # el operador pueda reintentar sin perder el punto de reanudación.
        next_cursor = faculty_backfill_cursor(after[0], after[1])

    return {
        "processed": processed,
        "matched": matched,
        "skipped": skipped,
        "llm_unavailable": llm_unavailable,
        "llm_misses": llm_misses,
        "matches": match_rows,
        "deferred": deferred,
        "cursor": next_cursor,
        "done": not llm_unavailable and len(window) < limit,
    }
