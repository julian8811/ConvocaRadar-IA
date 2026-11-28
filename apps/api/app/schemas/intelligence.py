"""Schemas for the 5 Institutional Intelligence pillars."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


# ── Pillar 1: Research Groups & External Partners ─────────────────────────────
class ResearchGroupCreate(BaseModel):
    faculty_id: str | None = None
    name: str = Field(min_length=2, max_length=240)
    colciencias_code: str | None = None
    category: str = ""
    leader_name: str = ""
    leader_email: str = ""
    research_lines: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    gruplac_url: str | None = None
    active: bool = True


class ResearchGroupUpdate(BaseModel):
    faculty_id: str | None = None
    name: str | None = Field(default=None, min_length=2, max_length=240)
    colciencias_code: str | None = None
    category: str | None = None
    leader_name: str | None = None
    leader_email: str | None = None
    research_lines: list[str] | None = None
    keywords: list[str] | None = None
    gruplac_url: str | None = None
    active: bool | None = None


class ResearchGroupRead(BaseModel):
    id: str
    organization_id: str
    faculty_id: str | None = None
    name: str
    colciencias_code: str | None = None
    category: str
    leader_name: str
    leader_email: str
    research_lines: list[str]
    keywords: list[str]
    gruplac_url: str | None = None
    active: bool
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


PartnerType = Literal["company", "university", "ngo", "government", "international", "other"]


class ExternalPartnerCreate(BaseModel):
    name: str = Field(min_length=2, max_length=240)
    partner_type: PartnerType = "company"
    country: str = "Colombia"
    sector: str = ""
    website: str | None = None
    contact_name: str = ""
    contact_email: str = ""
    capabilities: list[str] = Field(default_factory=list)
    agreement_status: Literal["active", "mou", "prospect", "inactive"] = "active"
    notes: str = ""


class ExternalPartnerUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=240)
    partner_type: PartnerType | None = None
    country: str | None = None
    sector: str | None = None
    website: str | None = None
    contact_name: str | None = None
    contact_email: str | None = None
    capabilities: list[str] | None = None
    agreement_status: Literal["active", "mou", "prospect", "inactive"] | None = None
    notes: str | None = None


class ExternalPartnerRead(BaseModel):
    id: str
    organization_id: str
    name: str
    partner_type: str
    country: str
    sector: str
    website: str | None = None
    contact_name: str
    contact_email: str
    capabilities: list[str]
    agreement_status: str
    notes: str
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class RecommendedGroupMatch(BaseModel):
    group: ResearchGroupRead
    score: float
    matched_terms: list[str]
    rationale: str


class RecommendedPartnerMatch(BaseModel):
    partner: ExternalPartnerRead
    score: float
    matched_terms: list[str]
    rationale: str


class RecommendedTeamRead(BaseModel):
    opportunity_id: str
    recommended_groups: list[RecommendedGroupMatch]
    recommended_partners: list[RecommendedPartnerMatch]
    alliance_notes: list[str]


# ── Pillar 2: Auto-Fetch TdR & Co-Financing Budget ────────────────────────────
class AutoFetchTdrRequest(BaseModel):
    max_files: int = Field(default=3, ge=1, le=5)
    run_analysis: bool = True


class AutoFetchDocumentItem(BaseModel):
    document_id: str
    file_name: str
    source_url: str
    checksum: str
    deduplicated: bool
    extracted_chars: int


class AutoFetchTdrResult(BaseModel):
    opportunity_id: str
    scanned_urls: list[str]
    discovered_pdf_urls: list[str]
    downloaded: list[AutoFetchDocumentItem]
    skipped: list[str]
    analysis: dict[str, Any] | None = None


class BudgetLineItem(BaseModel):
    rubro: str = Field(min_length=1, max_length=180)
    description: str = ""
    requested_amount: float = Field(default=0.0, ge=0.0)
    cofinancing_cash: float = Field(default=0.0, ge=0.0)
    cofinancing_inkind: float = Field(default=0.0, ge=0.0)


class ProposalBudgetUpsert(BaseModel):
    currency: str = Field(default="COP", min_length=3, max_length=8)
    items: list[BudgetLineItem] = Field(default_factory=list)
    notes: str = ""


class ProposalBudgetRead(BaseModel):
    id: str
    organization_id: str
    opportunity_id: str
    created_by: str | None = None
    currency: str
    total_requested: float
    total_cofinancing_cash: float
    total_cofinancing_inkind: float
    total_project: float
    cofinancing_ratio_pct: float
    items: list[BudgetLineItem]
    notes: str
    created_at: datetime
    updated_at: datetime


# ── Pillar 3: Institutional Memory & Proposal Copilot ─────────────────────────
AssetType = Literal["laboratory", "capacity", "project", "endorsement_template", "indicator"]


class InstitutionalAssetCreate(BaseModel):
    faculty_id: str | None = None
    asset_type: AssetType = "capacity"
    title: str = Field(min_length=2, max_length=240)
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    evidence_url: str | None = None
    metrics: dict[str, Any] = Field(default_factory=dict)


class InstitutionalAssetUpdate(BaseModel):
    faculty_id: str | None = None
    asset_type: AssetType | None = None
    title: str | None = Field(default=None, min_length=2, max_length=240)
    description: str | None = None
    tags: list[str] | None = None
    evidence_url: str | None = None
    metrics: dict[str, Any] | None = None


class InstitutionalAssetRead(BaseModel):
    id: str
    organization_id: str
    faculty_id: str | None = None
    asset_type: str
    title: str
    description: str
    tags: list[str]
    evidence_url: str | None = None
    metrics: dict[str, Any]
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class ProposalDraftRequest(BaseModel):
    project_title: str | None = None
    lead_group_id: str | None = None
    partner_ids: list[str] = Field(default_factory=list)
    extra_context: str = ""
    use_llm: bool = True
    format: Literal["json", "md", "docx"] = "json"


class NetworkImportResult(BaseModel):
    entity: str
    created: int
    skipped: int
    errors: list[str]


class NotificationItemRead(BaseModel):
    id: str
    alert_type: str
    subject: str
    message: str
    opportunity_id: str | None = None
    status: str
    created_at: datetime


class NotificationsFeedRead(BaseModel):
    unread_count: int
    items: list[NotificationItemRead]


class ProposalDraftSection(BaseModel):
    criterion: str
    heading: str
    content: str
    supporting_assets: list[str] = Field(default_factory=list)


class ProposalDraftRead(BaseModel):
    opportunity_id: str
    project_title: str
    mode: Literal["llm", "deterministic"]
    markdown: str
    sections: list[ProposalDraftSection]
    matched_groups: list[str]
    matched_assets: list[str]


# ── Pillar 4: Quick Capture, OIDC SSO, Faculty Bulletins & Share Links ────────
class QuickCaptureRequest(BaseModel):
    url: str | None = None
    raw_text: str | None = None
    title: str | None = None
    entity: str | None = None
    country: str = "Colombia"
    category: str = "general"


class SsoConfigRead(BaseModel):
    enabled: bool
    provider: str
    allowed_domains: list[str]
    login_url: str | None = None


class FacultyBulletinRequest(BaseModel):
    faculty_id: str
    title: str | None = None
    limit: int = Field(default=25, ge=1, le=200)
    create_share_link: bool = True
    expires_in_days: int | None = Field(default=14, ge=1, le=365)


class ReportShareLinkCreate(BaseModel):
    label: str = ""
    expires_in_days: int | None = Field(default=14, ge=1, le=365)


class ReportShareLinkRead(BaseModel):
    id: str
    organization_id: str
    report_id: str
    token: str
    label: str
    expires_at: datetime | None = None
    revoked: bool
    view_count: int
    last_viewed_at: datetime | None = None
    created_at: datetime
    share_path: str

    model_config = {"from_attributes": True}


class FacultyBulletinResult(BaseModel):
    report_id: str
    title: str
    faculty_id: str
    faculty_name: str
    opportunity_count: int
    share_link: ReportShareLinkRead | None = None


# ── Pillar 5: Selector Diagnostics & Post-Award Tracking ──────────────────────
class SelectorDiagnosticRequest(BaseModel):
    url: str | None = None
    apply: bool = False


class SelectorCandidateRead(BaseModel):
    selector: str
    match_count: int
    link_count: int
    sample_titles: list[str]
    confidence: float


class SelectorDiagnosticRead(BaseModel):
    source_id: str
    tested_url: str
    http_status: int | None = None
    reachable: bool
    waf_suspected: bool
    diagnosis: str
    current_selectors: dict[str, Any]
    candidates: list[SelectorCandidateRead]
    applied: bool = False


DeliverableStatus = Literal["pending", "in_progress", "submitted", "approved"]
PostAwardOutcome = Literal["submitted", "under_review", "awarded", "rejected", "withdrawn"]


class DeliverableItem(BaseModel):
    title: str = Field(min_length=1, max_length=240)
    due_date: str | None = None
    status: DeliverableStatus = "pending"
    notes: str = ""


class PostAwardCreate(BaseModel):
    opportunity_id: str | None = None
    endorsement_request_id: str | None = None
    project_title: str = Field(min_length=2, max_length=300)
    outcome: PostAwardOutcome = "submitted"
    awarded_amount: float | None = Field(default=None, ge=0.0)
    currency: str = Field(default="COP", min_length=3, max_length=8)
    submitted_at: datetime | None = None
    decision_at: datetime | None = None
    evaluator_feedback: str = ""
    lessons_learned: str = ""
    deliverables: list[DeliverableItem] = Field(default_factory=list)


class PostAwardUpdate(BaseModel):
    project_title: str | None = Field(default=None, min_length=2, max_length=300)
    outcome: PostAwardOutcome | None = None
    awarded_amount: float | None = Field(default=None, ge=0.0)
    currency: str | None = Field(default=None, min_length=3, max_length=8)
    submitted_at: datetime | None = None
    decision_at: datetime | None = None
    evaluator_feedback: str | None = None
    lessons_learned: str | None = None
    deliverables: list[DeliverableItem] | None = None


class PostAwardRead(BaseModel):
    id: str
    organization_id: str
    opportunity_id: str | None = None
    endorsement_request_id: str | None = None
    project_title: str
    outcome: str
    awarded_amount: float | None = None
    currency: str
    submitted_at: datetime | None = None
    decision_at: datetime | None = None
    evaluator_feedback: str
    lessons_learned: str
    deliverables: list[DeliverableItem]
    created_by: str | None = None
    created_at: datetime
    updated_at: datetime
