"""Opportunity-related Pydantic schemas."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, model_validator


class OpportunityCreate(BaseModel):
    source_id: str | None = None
    external_id: str | None = None
    title: str
    entity: str
    country: str = "Colombia"
    region: str | None = None
    categories: list[str] = Field(default_factory=list)
    topics: list[str] = Field(default_factory=list)
    description: str = ""
    summary: str = ""
    raw_text: str = ""
    official_url: str | None = None
    application_url: str | None = None
    open_date: datetime | None = None
    close_date: datetime | None = None
    funding_amount_value: float | None = None
    funding_amount_currency: str | None = None
    funding_amount_raw: str | None = None
    eligible_applicants: list[str] = Field(default_factory=list)
    requirements: list[str] = Field(default_factory=list)
    documents_required: list[str] = Field(default_factory=list)
    evaluation_criteria: list[str] = Field(default_factory=list)
    restrictions: list[str] = Field(default_factory=list)
    risk_flags: list[str] = Field(default_factory=list)
    language: str = "auto"
    confidence_score: float = 0.5


class OpportunityUpdate(BaseModel):
    user_status: str | None = None
    is_favorite: bool | None = None
    summary: str | None = None
    requirements: list[str] | None = None
    risk_flags: list[str] | None = None
    # Curator fields (admin/manager only)
    title: str | None = None
    entity: str | None = None
    country: str | None = None
    description: str | None = None
    official_url: str | None = None
    application_url: str | None = None
    open_date: datetime | None = None
    close_date: datetime | None = None
    status: str | None = None
    funding_amount_value: float | None = None
    funding_amount_currency: str | None = None
    funding_amount_raw: str | None = None


class OpportunityRead(OpportunityCreate):
    id: str
    organization_id: str | None
    slug: str
    status: str
    sector: str | None = None
    user_status: str
    is_favorite: bool
    assigned_to_user_id: str | None = None
    lead_faculty_id: str | None = None
    awarded_amount: float | None = None
    first_seen_at: datetime
    last_seen_at: datetime
    created_at: datetime

    model_config = {"from_attributes": True}

    @model_validator(mode="after")
    def reconcile_deadline_status(self):
        """Stored status goes stale; deadline always wins on read."""
        from app.services.opportunity import inferred_opportunity_status

        self.status = inferred_opportunity_status(
            self.close_date,
            " ".join(part for part in (self.title, self.summary, self.raw_text) if part),
        )
        return self


class OpportunityList(BaseModel):
    items: list[OpportunityRead]
    total: int
    page: int
    page_size: int


class OpportunitySemanticMatch(BaseModel):
    opportunity: OpportunityRead
    similarity: float


class OpportunitySemanticList(BaseModel):
    query: str
    items: list[OpportunitySemanticMatch]


class OpportunityDocumentRead(BaseModel):
    id: str
    opportunity_id: str
    file_name: str
    file_type: str
    file_url: str | None = None
    storage_path: str | None = None
    checksum: str | None = None
    created_at: datetime

    model_config = {"from_attributes": True}


class ScoreRead(BaseModel):
    id: str
    opportunity_id: str
    organization_id: str
    score: float
    priority: str
    reasons: list[str]
    warnings: list[str]
    calculated_at: datetime

    model_config = {"from_attributes": True}


class OpportunityRevisionRead(BaseModel):
    id: str
    opportunity_id: str
    field: str
    old_value: str | None = None
    new_value: str | None = None
    detected_at: datetime

    model_config = {"from_attributes": True}


class OpportunityMatchRead(BaseModel):
    id: str
    opportunity_id: str
    faculty_id: str
    faculty_key: str
    faculty_name: str
    faculty_color: str
    axis_id: str
    axis_key: str
    axis_label: str
    embedding_score: float
    llm_score: float | None = None
    final_score: float
    reasons: list[Any] | dict[str, Any] = Field(default_factory=list)
    # ``suggested`` = propuesta de la máquina; ``confirmed``/``rejected`` son
    # decisión humana (S4). La UI necesita el estado para etiquetar la
    # sugerencia y ofrecer confirmar/rechazar.
    status: str
    verified_by: str | None = None
    created_at: datetime


class OpportunityCompareItem(BaseModel):
    opportunity: OpportunityRead
    latest_score: ScoreRead | None = None
    matches: list[OpportunityMatchRead] = Field(default_factory=list)


class OpportunityWorkflowUpdate(BaseModel):
    user_status: str | None = None
    assigned_to_user_id: str | None = None
    lead_faculty_id: str | None = None
    awarded_amount: float | None = None


class OpportunityNoteCreate(BaseModel):
    content: str = Field(min_length=1, max_length=4000)


class OpportunityNoteRead(BaseModel):
    id: str
    organization_id: str
    opportunity_id: str
    author_user_id: str
    author_name: str
    author_email: str
    content: str
    mentions: list[str] = Field(default_factory=list)
    created_at: datetime


class ChecklistItemCreate(BaseModel):
    label: str = Field(min_length=1, max_length=500)
    category: str = "document"
    document_id: str | None = None


class ChecklistItemUpdate(BaseModel):
    label: str | None = None
    category: str | None = None
    completed: bool | None = None
    document_id: str | None = None


class ChecklistItemRead(BaseModel):
    id: str
    organization_id: str
    opportunity_id: str
    label: str
    category: str
    completed: bool
    document_id: str | None = None
    completed_by: str | None = None
    completed_at: datetime | None = None
    created_at: datetime

    model_config = {"from_attributes": True}


class CalendarEventRead(BaseModel):
    opportunity_id: str
    title: str
    entity: str
    country: str
    status: str
    user_status: str
    close_date: datetime
    days_to_close: int
    urgency: str
    funding_amount_raw: str | None = None
    funding_amount_value: float | None = None
    official_url: str | None = None


class TdrAnalysisRead(BaseModel):
    document_id: str
    file_name: str
    summary: str
    eligible_expenses: list[str] = Field(default_factory=list)
    cofinancing_required: str | None = None
    budget_caps: list[str] = Field(default_factory=list)
    incompatibilities: list[str] = Field(default_factory=list)
    evaluation_rubric: list[str] = Field(default_factory=list)
    key_dates: list[str] = Field(default_factory=list)
    text_length: int = 0


class OpportunityQaRequest(BaseModel):
    question: str = Field(min_length=3, max_length=1000)


class OpportunityQaCitation(BaseModel):
    source: str
    excerpt: str


class OpportunityQaRead(BaseModel):
    question: str
    answer: str
    grounded: bool
    citations: list[OpportunityQaCitation] = Field(default_factory=list)


class EligibilityCheckRead(BaseModel):
    verdict: str
    verdict_label: str
    score: int
    matched_strengths: list[str] = Field(default_factory=list)
    partner_requirements: list[str] = Field(default_factory=list)
    blockers: list[str] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)
