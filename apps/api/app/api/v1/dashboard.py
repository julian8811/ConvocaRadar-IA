from datetime import UTC, datetime, timedelta
import time

from fastapi import APIRouter, Depends, Response
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.api.deps import get_current_organization, get_current_user
from app.db.session import get_db
from app.models import (
    Opportunity,
    OpportunityScore,
    Organization,
    OrganizationProfile,
    Source,
    SourceRun,
    User,
)
from app.schemas import (
    DashboardOpportunityItem,
    DashboardProfileSummary,
    DashboardSummaryRead,
    HealthRead,
    PipelineRead,
    TriageRead,
)
from app.services import (
    build_opportunity_query,
    get_category_distribution,
    get_closing_soon,
    get_closing_soon_7d,
    get_cohort_breakdown,
    get_country_breakdown,
    get_data_coverage,
    get_funding_ranges,
    get_health_kpis,
    get_last_sweep_summary,
    get_opportunities_timeline,
    get_review_queue,
    get_score_distribution,
    get_source_contribution,
    get_source_health_summaries,
    get_sources_health,
    get_status_breakdown,
    get_top_scored,
    is_noise_payload,
)

router = APIRouter()

# ── Simple in-memory cache for /dashboard/health ──────────────────────
# The background source sweep saturates the DB and makes the health endpoint slow.
# A short 15s TTL module-level dict protects DB load while a lightweight DB
# freshness watermark auto-invalidates whenever runs or opportunities change.
_health_cache: dict[str, tuple[float, tuple | None, HealthRead]] = {}
HEALTH_CACHE_TTL_SECONDS = 15


def _health_freshness_watermark(db: Session, organization_id: str) -> tuple | None:
    """Return a cheap hashable snapshot of source-run and opportunity freshness."""
    try:
        opp_scope = or_(
            Opportunity.organization_id == organization_id,
            Opportunity.organization_id.is_(None),
        )
        source_scope = or_(
            Source.organization_id == organization_id,
            Source.organization_id.is_(None),
        )
        opp_row = db.execute(
            select(func.count(Opportunity.id), func.max(Opportunity.updated_at)).where(opp_scope)
        ).one()
        src_row = db.execute(
            select(func.count(Source.id), func.max(Source.last_run_at)).where(
                source_scope, Source.enabled.is_(True)
            )
        ).one()
        run_row = db.execute(
            select(
                func.count(SourceRun.id),
                func.max(SourceRun.finished_at),
                func.max(SourceRun.created_at),
            )
            .join(Source, Source.id == SourceRun.source_id)
            .where(source_scope)
        ).one()
        return (
            int(opp_row[0] or 0),
            opp_row[1].isoformat() if opp_row[1] else None,
            int(src_row[0] or 0),
            src_row[1].isoformat() if src_row[1] else None,
            int(run_row[0] or 0),
            run_row[1].isoformat() if run_row[1] else None,
            run_row[2].isoformat() if run_row[2] else None,
        )
    except Exception:
        return None


def _set_no_cache(response: Response) -> None:
    """Prevent browsers and intermediate proxies from caching dashboard JSON."""
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"


def invalidate_dashboard_health_cache(organization_id: str | None = None) -> None:
    """Clear the cached /dashboard/health payload for one org or all orgs."""
    if organization_id is None:
        _health_cache.clear()
        return
    _health_cache.pop(f"health:{organization_id}", None)

PROFILE_CHECKS: list[tuple[str, str]] = [
    ("description", "Descripción institucional"),
    ("areas_of_interest", "Áreas de interés"),
    ("funding_types", "Tipos de financiación"),
    ("organization_type", "Tipo de organización"),
    ("preferred_currencies", "Monedas preferidas"),
]

STATUS_LABELS = {
    "open": "Abiertas",
    "closing_soon": "Cierran pronto",
    "closed": "Cerradas",
    "unknown": "Sin fecha",
}


def _profile_summary(profile: OrganizationProfile | None) -> DashboardProfileSummary:
    if profile is None:
        return DashboardProfileSummary(
            completeness=0.0, missing_fields=[label for _, label in PROFILE_CHECKS]
        )

    filled = 0
    missing: list[str] = []
    for field, label in PROFILE_CHECKS:
        value = getattr(profile, field)
        has_value = bool(value.strip()) if isinstance(value, str) else bool(value)
        if field == "organization_type":
            has_value = profile.organization_type not in {"", "other"}
        if has_value:
            filled += 1
        else:
            missing.append(label)

    completeness = round((filled / len(PROFILE_CHECKS)) * 100, 1) if PROFILE_CHECKS else 0.0
    return DashboardProfileSummary(completeness=completeness, missing_fields=missing)


def _days_to_close(close_date: datetime | None) -> int | None:
    if close_date is None:
        return None
    return max((close_date - datetime.now(UTC).replace(tzinfo=None)).days, 0)


def _to_opportunity_item(
    opportunity: Opportunity, score: OpportunityScore | None = None
) -> DashboardOpportunityItem:
    return DashboardOpportunityItem(
        id=opportunity.id,
        title=opportunity.title,
        entity=opportunity.entity,
        country=opportunity.country,
        status=opportunity.status,
        close_date=opportunity.close_date,
        funding_amount_raw=opportunity.funding_amount_raw,
        funding_amount_value=opportunity.funding_amount_value,
        funding_amount_currency=opportunity.funding_amount_currency,
        score=score.score if score else None,
        priority=score.priority if score else None,
        days_to_close=_days_to_close(opportunity.close_date),
    )


def _visible_opportunity(opportunity: Opportunity) -> bool:
    """Filter out noise and closed/expired opportunities from dashboard views."""
    if is_noise_payload(opportunity.title, opportunity.summary, opportunity.raw_text):
        return False
    # Hide opportunities that are marked as closed or have a past close_date
    if opportunity.status == "closed":
        return False
    if opportunity.close_date and opportunity.close_date < datetime.now(UTC).replace(
        tzinfo=None
    ) - timedelta(days=1):
        return False
    return True


@router.get("/dashboard/summary", response_model=DashboardSummaryRead)
def get_dashboard_summary(
    response: Response,
    organization: Organization = Depends(get_current_organization),
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> DashboardSummaryRead:
    """PR B-1c deprecated alias for the legacy /dashboard/summary endpoint.

    The /dashboard/{triage,pipeline,health} endpoints are the new canonical
    sources of truth. This alias merges the same data into the original
    ``DashboardSummaryRead`` shape so the existing e2e spec and any external
    clients keep working. Removal is targeted for the release after
    ``Sat, 01 Aug 2026`` (RFC 8594 Sunset).

    Deprecation headers are emitted on every response:

    * ``Deprecation: true`` (RFC 9745)
    * ``Sunset: Sat, 01 Aug 2026 00:00:00 GMT`` (RFC 8594)
    * ``Link: </api/v1/dashboard/triage|pipeline|health>; rel="successor-version"``

    The ``embeddings_coverage`` field is now ``float | None`` (``None`` when
    the org has zero opportunities) so a fresh org no longer reads as
    "0% embeddings — broken".
    """
    _set_no_cache(response)
    response.headers["Deprecation"] = "true"
    response.headers["Sunset"] = "Sat, 01 Aug 2026 00:00:00 GMT"
    response.headers["Link"] = (
        '</api/v1/dashboard/triage>; rel="successor-version", '
        '</api/v1/dashboard/pipeline>; rel="successor-version", '
        '</api/v1/dashboard/health>; rel="successor-version"'
    )

    opportunity_scope = or_(
        Opportunity.organization_id == organization.id, Opportunity.organization_id.is_(None)
    )
    source_scope = or_(Source.organization_id == organization.id, Source.organization_id.is_(None))

    # ---- Reusable: kpis, breakdowns, data_coverage, source health ----
    kpis = get_health_kpis(db, organization.id)
    status_breakdown = get_status_breakdown(db, organization.id)
    country_breakdown = get_country_breakdown(db, organization.id)
    data_coverage = get_data_coverage(db, organization.id)
    degraded_sources, failing_sources, source_alerts = get_source_health_summaries(
        db, organization.id
    )

    # ---- Alias-specific: top_scored + closing_soon keep the legacy
    # ``DashboardOpportunityItem`` shape (entity, country, status,
    # close_date, funding_amount_value/raw/currency) so any external client
    # still consuming the merged summary continues to receive a compatible
    # response. The new /dashboard/pipeline endpoint exposes a slimmer
    # ``PipelineOpportunityItem`` (id, title, country, currency, funding,
    # days_to_close, score, reasons, source_key).
    score_rows = list(
        db.execute(
            select(Opportunity, OpportunityScore)
            .join(OpportunityScore, OpportunityScore.opportunity_id == Opportunity.id)
            .where(
                OpportunityScore.organization_id == organization.id,
                opportunity_scope,
            )
            .order_by(OpportunityScore.score.desc(), OpportunityScore.calculated_at.desc())
            .limit(40)
        )
    )
    top_scored: list[DashboardOpportunityItem] = []
    seen_scores: set[str] = set()
    for opportunity, score in score_rows:
        if opportunity.id in seen_scores or not _visible_opportunity(opportunity):
            continue
        seen_scores.add(opportunity.id)
        top_scored.append(_to_opportunity_item(opportunity, score))
        if len(top_scored) >= 8:
            break

    closing_soon = [
        _to_opportunity_item(item)
        for item in db.scalars(
            build_opportunity_query(organization.id, status="closing_soon").limit(8)
        )
        if _visible_opportunity(item)
    ]

    profile = db.scalar(
        select(OrganizationProfile).where(OrganizationProfile.organization_id == organization.id)
    )

    return DashboardSummaryRead(
        total_opportunities=kpis.total,
        open_opportunities=kpis.open,
        closing_soon_opportunities=kpis.closing_soon,
        high_match_opportunities=kpis.high_match,
        top_scored=top_scored,
        closing_soon=closing_soon,
        status_breakdown=status_breakdown,
        country_breakdown=country_breakdown,
        degraded_sources=degraded_sources,
        failing_sources=failing_sources,
        source_alerts=source_alerts,
        data_coverage=data_coverage,
        profile=_profile_summary(profile),
    )


@router.get("/dashboard/triage", response_model=TriageRead)
def get_dashboard_triage(
    response: Response,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    org: Organization = Depends(get_current_organization),
) -> TriageRead:
    """PR B-1a: action-oriented triage list for the consultor persona.

    Returns a short list of things to do today:

    * review_queue: items the user has marked for review or kept, ordered
      by close_date ASC (soonest first, NULL last).
    * closing_soon_7d: any opportunity closing within 7 days, regardless
      of user_status, ordered by close_date ASC.
    """
    _set_no_cache(response)
    return TriageRead(
        review_queue=get_review_queue(db, org.id, limit=8),
        closing_soon_7d=get_closing_soon_7d(db, org.id, limit=8),
    )


@router.get("/dashboard/pipeline", response_model=PipelineRead)
def get_dashboard_pipeline(
    response: Response,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    org: Organization = Depends(get_current_organization),
) -> PipelineRead:
    """PR B-1b: lists lane of the dashboard for the consultor persona.

    Returns two focused slices:

    * top_scored — the highest-scoring opportunities for the current org,
      each with a numeric ``score`` and a list of ``reasons`` explaining it.
    * closing_soon — items whose close_date falls in [0, 30] days, ordered
      by close_date ASC (soonest first). Excludes already-closed
      (days_to_close < 0) and undated (close_date IS NULL) opportunities.
    """
    _set_no_cache(response)
    return PipelineRead(
        top_scored=get_top_scored(db, org.id, limit=8),
        closing_soon=get_closing_soon(db, org.id, limit=8, days_window=30),
    )


@router.get("/dashboard/health", response_model=HealthRead)
def get_dashboard_health(
    response: Response,
    refresh: bool = False,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    org: Organization = Depends(get_current_organization),
) -> HealthRead:
    """PR B-1c: health lane of the dashboard for the consultor persona."""
    _set_no_cache(response)
    cache_key = f"health:{org.id}"
    now_time = time.monotonic()
    watermark = _health_freshness_watermark(db, org.id)
    if not refresh and watermark is not None:
        entry = _health_cache.get(cache_key)
        if entry:
            ts, cached_watermark, payload = entry
            if (
                payload
                and cached_watermark == watermark
                and (now_time - ts) < HEALTH_CACHE_TTL_SECONDS
            ):
                return payload

    try:
        degraded, failing, source_alerts = get_source_health_summaries(db, org.id)
        kpis = get_health_kpis(db, org.id)
        status_bd = get_status_breakdown(db, org.id)
        country_bd = get_country_breakdown(db, org.id)
        coverage = get_data_coverage(db, org.id)
        sources_h = get_sources_health(db, org.id)
        score_dist = _safe_call(get_score_distribution, db, org.id)
        funding = _safe_call(get_funding_ranges, db, org.id)
        contrib = _safe_call(get_source_contribution, db, org.id)
        timeline = _safe_call(get_opportunities_timeline, db, org.id)
        cat_dist = _safe_call(get_category_distribution, db, org.id)
        # T4: per-tier cohort counts ride along additively; _safe_call keeps
        # the health lane resilient (empty list when the query fails).
        cohort = _safe_call(get_cohort_breakdown, db, org.id)
        last_sweep = _safe_call_optional(get_last_sweep_summary, db, org.id)
        payload = HealthRead(
            kpis=kpis,
            status_breakdown=status_bd,
            country_breakdown=country_bd,
            data_coverage=coverage,
            sources_health=sources_h,
            failing_sources=failing,
            degraded_sources=degraded,
            source_alerts=source_alerts,
            score_distribution=score_dist,
            funding_ranges=funding,
            source_contribution=contrib,
            opportunities_timeline=timeline,
            category_distribution=cat_dist,
            cohort_breakdown=cohort,
            last_sweep=last_sweep,
        )
        if watermark is not None:
            _health_cache[cache_key] = (now_time, watermark, payload)
        return payload
    except Exception:
        # Fallback: return whatever we can without the analytics
        kpis = get_health_kpis(db, org.id)
        return HealthRead(
            kpis=kpis,
            status_breakdown=get_status_breakdown(db, org.id),
            country_breakdown=get_country_breakdown(db, org.id),
            data_coverage=get_data_coverage(db, org.id),
            sources_health=get_sources_health(db, org.id),
            failing_sources=0,
            degraded_sources=0,
            source_alerts=[],
            last_sweep=_safe_call_optional(get_last_sweep_summary, db, org.id),
        )


def _safe_call(fn, db, org_id):
    try:
        return fn(db, org_id)
    except Exception:
        return []


def _safe_call_optional(fn, db, org_id):
    try:
        return fn(db, org_id)
    except Exception:
        return None


@router.get("/dashboard/roi")
def get_dashboard_roi(
    response: Response,
    organization: Organization = Depends(get_current_organization),
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Institutional ROI analytics: pipeline funnel, awarded vs potential amounts, faculty breakdown."""
    _set_no_cache(response)
    from sqlalchemy import func

    from app.models import (
        EndorsementRequest,
        Faculty,
        OpportunityAxisMatch,
        OpportunityStatus,
        PendingOpportunity,
    )
    from app.schemas import (
        RoiFacultyBreakdown,
        RoiFunderBreakdown,
        RoiStageCount,
        RoiSummaryRead,
    )

    opp_scope = or_(
        Opportunity.organization_id == organization.id,
        Opportunity.organization_id.is_(None),
    )
    active_opps = list(
        db.scalars(
            select(Opportunity).where(
                opp_scope,
                Opportunity.status != OpportunityStatus.archived.value,
            )
        )
    )

    stage_labels = {
        "review": "En evaluación",
        "approved": "Aprobadas / Formulación",
        "drafting": "En redacción",
        "endorsement": "Aval institucional",
        "submitted": "Postuladas",
        "won": "Adjudicadas",
        "lost": "No seleccionadas",
    }
    stage_counts: dict[str, int] = {k: 0 for k in stage_labels}
    potential_amount = 0.0
    awarded_amount = 0.0
    funder_map: dict[str, tuple[int, float]] = {}

    for opp in active_opps:
        if is_noise_payload(opp.title, opp.summary, opp.raw_text):
            continue
        st = opp.user_status or "review"
        if st == "apply":
            st = "approved"
        elif st == "discarded":
            st = "lost"
        elif st not in stage_counts:
            st = "review"
        stage_counts[st] += 1

        if st not in {"review", "lost"} and opp.funding_amount_value:
            potential_amount += float(opp.funding_amount_value)
        if st == "won":
            awarded_amount += float(opp.awarded_amount or opp.funding_amount_value or 0.0)

        ent = (opp.entity or "Sin entidad").strip() or "Sin entidad"
        c, tot = funder_map.get(ent, (0, 0.0))
        funder_map[ent] = (c + 1, tot + float(opp.funding_amount_value or 0.0))

    total_active = sum(stage_counts.values())
    tracked_count = sum(v for k, v in stage_counts.items() if k != "review")
    submitted_count = stage_counts["submitted"] + stage_counts["won"] + stage_counts["lost"]
    won_count = stage_counts["won"]
    conversion_rate = round((won_count / submitted_count) * 100, 1) if submitted_count else 0.0

    faculties = list(
        db.scalars(
            select(Faculty).where(Faculty.organization_id == organization.id).order_by(Faculty.key)
        )
    )
    # Build the mapping explicitly: `dict(rows)` made the value type collapse to
    # the Row type, so `.get(fac.id, 0)` below looked like a bytes lookup.
    match_counts: dict[str, int] = {
        str(faculty_id): int(count)
        for faculty_id, count in db.execute(
            select(OpportunityAxisMatch.faculty_id, func.count(OpportunityAxisMatch.id))
            .where(OpportunityAxisMatch.organization_id == organization.id)
            .group_by(OpportunityAxisMatch.faculty_id)
        ).all()
    }
    by_faculty: list[RoiFacultyBreakdown] = []
    for fac in faculties:
        fac_opps = [o for o in active_opps if o.lead_faculty_id == fac.id]
        fac_awarded = sum(
            float(o.awarded_amount or o.funding_amount_value or 0.0)
            for o in fac_opps
            if o.user_status == "won"
        )
        by_faculty.append(
            RoiFacultyBreakdown(
                faculty_id=fac.id,
                faculty_name=fac.name,
                matches_count=int(match_counts.get(fac.id, 0)),
                pipeline_count=len(fac_opps),
                awarded_amount=round(fac_awarded, 2),
            )
        )

    top_funders = [
        RoiFunderBreakdown(
            entity=ent,
            count=cnt,
            total_potential_amount=round(amt, 2),
        )
        for ent, (cnt, amt) in sorted(
            funder_map.items(), key=lambda kv: (kv[1][0], kv[1][1]), reverse=True
        )[:6]
    ]

    endorsement_rows = list(
        db.execute(
            select(EndorsementRequest.status, func.count(EndorsementRequest.id))
            .where(EndorsementRequest.organization_id == organization.id)
            .group_by(EndorsementRequest.status)
        ).all()
    )
    endorsement_counts = {str(st): int(cnt) for st, cnt in endorsement_rows}

    pending_backlog = (
        db.scalar(
            select(func.count(PendingOpportunity.id)).where(
                PendingOpportunity.status == "pending",
                or_(
                    PendingOpportunity.organization_id == organization.id,
                    PendingOpportunity.organization_id.is_(None),
                ),
            )
        )
        or 0
    )
    short_summaries = sum(
        1 for o in active_opps if not o.summary or len(o.summary.strip()) < 40
    )

    return RoiSummaryRead(
        total_active=total_active,
        tracked_count=tracked_count,
        submitted_count=submitted_count,
        won_count=won_count,
        conversion_rate=conversion_rate,
        pipeline_potential_amount=round(potential_amount, 2),
        awarded_total_amount=round(awarded_amount, 2),
        stage_funnel=[
            RoiStageCount(stage=k, label=lbl, count=stage_counts[k])
            for k, lbl in stage_labels.items()
        ],
        by_faculty=by_faculty,
        top_funders=top_funders,
        endorsement_counts=endorsement_counts,
        pending_backlog_count=int(pending_backlog),
        short_summary_count=short_summaries,
    )
