"""Dashboard-related Pydantic schemas (triage, pipeline, health)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.source import SourceHealthRead


class DashboardBreakdownItem(BaseModel):
    name: str
    total: int


class DashboardOpportunityItem(BaseModel):
    id: str
    title: str
    entity: str
    country: str
    status: str
    close_date: datetime | None = None
    funding_amount_raw: str | None = None
    funding_amount_value: float | None = None
    funding_amount_currency: str | None = None
    score: float | None = None
    priority: str | None = None
    days_to_close: int | None = None


class DashboardSourceAlert(BaseModel):
    source_id: str
    name: str
    status: Literal["degraded", "failing"]


class DashboardDataCoverage(BaseModel):
    with_summary: int
    with_amount: int
    with_close_date: int
    with_source: int
    embeddings_coverage: float | None = None


class DashboardProfileSummary(BaseModel):
    completeness: float
    missing_fields: list[str]


class DashboardSummaryRead(BaseModel):
    total_opportunities: int
    open_opportunities: int
    closing_soon_opportunities: int
    high_match_opportunities: int
    top_scored: list[DashboardOpportunityItem]
    closing_soon: list[DashboardOpportunityItem]
    status_breakdown: list[DashboardBreakdownItem]
    country_breakdown: list[DashboardBreakdownItem]
    degraded_sources: int
    failing_sources: int
    source_alerts: list[DashboardSourceAlert]
    data_coverage: DashboardDataCoverage
    profile: DashboardProfileSummary


class AdminMetricsRead(BaseModel):
    active_sources: int
    total_sources: int
    degraded_sources: int
    failing_sources: int
    stale_sources: int = 0
    opportunities: int
    open_opportunities: int
    closing_soon_opportunities: int
    embeddings_total: int = 0
    embeddings_missing: int = 0
    embeddings_coverage: float = 0.0
    failed_source_runs: int
    failed_tasks: int
    reports: int
    pending_alerts: int
    source_health_alerts: int
    sent_alerts: int
    audit_events: int


# ── Triage ──


class TriageOpportunityItem(BaseModel):
    id: str
    title: str
    country: str | None = None
    currency: str | None = None
    funding_amount: float | None = None
    days_to_close: int | None = None
    score: float | None = None
    source_key: str | None = None


class TriageRead(BaseModel):
    review_queue: list[TriageOpportunityItem]
    closing_soon_7d: list[TriageOpportunityItem]


# ── Pipeline ──


class PipelineOpportunityItem(BaseModel):
    id: str
    title: str
    country: str | None = None
    currency: str | None = None
    funding_amount: float | None = None
    days_to_close: int | None = None
    score: float | None = None
    reasons: list[str] = Field(default_factory=list)
    source_key: str | None = None


class PipelineRead(BaseModel):
    top_scored: list[PipelineOpportunityItem]
    closing_soon: list[PipelineOpportunityItem]


# ── Cohort (T4 fortalecer-201) ──


class CohortBreakdownItem(BaseModel):
    """New opportunities for one source tier over a trailing window.

    Additive only: existing KPI shapes are untouched, this rides along
    so the ≥30 convocatorias/mes goal can be read per cohort
    (strategic / complementary / experimental).
    """

    tier: str
    period_days: int
    new_opportunities: int


# ── Health ──


class HealthKpis(BaseModel):
    total: int
    open: int
    closing_soon: int
    high_match: int


class DashboardLastSweep(BaseModel):
    latest_run_at: datetime | None = None
    sweep_task_id: str | None = None
    sweep_status: str | None = None
    sweep_started_at: datetime | None = None
    sweep_finished_at: datetime | None = None
    enabled_sources: int = 0
    latest_ok: int = 0
    latest_degraded: int = 0
    latest_failed: int = 0
    latest_never_run: int = 0
    runs_last_24h: int = 0
    items_created_24h: int = 0
    items_updated_24h: int = 0


class HealthRead(BaseModel):
    kpis: HealthKpis
    status_breakdown: list[DashboardBreakdownItem]
    country_breakdown: list[DashboardBreakdownItem]
    data_coverage: DashboardDataCoverage
    sources_health: list[SourceHealthRead]
    failing_sources: int
    degraded_sources: int
    source_alerts: list[DashboardSourceAlert]
    score_distribution: list[DashboardBreakdownItem] = []
    funding_ranges: list[DashboardBreakdownItem] = []
    source_contribution: list[DashboardBreakdownItem] = []
    opportunities_timeline: list[DashboardBreakdownItem] = []
    category_distribution: list[DashboardBreakdownItem] = []
    cohort_breakdown: list[CohortBreakdownItem] = []
    last_sweep: DashboardLastSweep | None = None


class RoiStageCount(BaseModel):
    stage: str
    label: str
    count: int


class RoiFacultyBreakdown(BaseModel):
    faculty_id: str
    faculty_name: str
    matches_count: int
    pipeline_count: int
    awarded_amount: float


class RoiFunderBreakdown(BaseModel):
    entity: str
    count: int
    total_potential_amount: float


class RoiSummaryRead(BaseModel):
    total_active: int
    tracked_count: int
    submitted_count: int
    won_count: int
    conversion_rate: float
    pipeline_potential_amount: float
    awarded_total_amount: float
    stage_funnel: list[RoiStageCount] = Field(default_factory=list)
    by_faculty: list[RoiFacultyBreakdown] = Field(default_factory=list)
    top_funders: list[RoiFunderBreakdown] = Field(default_factory=list)
    endorsement_counts: dict[str, int] = Field(default_factory=dict)
    pending_backlog_count: int = 0
    short_summary_count: int = 0
