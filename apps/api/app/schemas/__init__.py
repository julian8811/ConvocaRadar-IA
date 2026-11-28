"""Re-export facade for backward-compatible ``from app.schemas import X`` imports.

All domain schemas are defined in their respective module files and re-exported
here so existing import paths continue to work. This facade can be removed in a
future cleanup once all callers import from the domain modules directly.
"""

# ── auth ──
from app.schemas.auth import (  # noqa: F401
    ChangePasswordRequest,
    ForgotPasswordRequest,
    LoginRequest,
    RegisterRequest,
    ResetPasswordRequest,
    Token,
    UserRead,
)

# ── org ──
from app.schemas.org import (  # noqa: F401
    EndorsementRequestCreate,
    EndorsementRequestRead,
    EndorsementRequestUpdate,
    MemberResetLinkRead,
    OrgMemberCreate,
    OrgMemberInviteRead,
    OrgMemberRead,
    OrganizationProfileRead,
    OrganizationProfileUpsert,
    OrganizationRead,
    OrganizationUpdate,
    RoleUpdateRequest,
)

# ── source ──
from app.schemas.source import (  # noqa: F401
    ConnectorProbeRequest,
    QuarantineItem,
    QuarantineRead,
    SourceBase,
    SourceCreate,
    SourceHealthRead,
    SourceRead,
    SourceRunCandidate,
    SourceRunComplete,
    SourceRunOverviewRead,
    SourceRunRead,
    SourceUpdate,
)

# ── opportunity ──
from app.schemas.opportunity import (  # noqa: F401
    CalendarEventRead,
    ChecklistItemCreate,
    ChecklistItemRead,
    ChecklistItemUpdate,
    EligibilityCheckRead,
    OpportunityCompareItem,
    OpportunityCreate,
    OpportunityDocumentRead,
    OpportunityList,
    OpportunityMatchRead,
    OpportunityNoteCreate,
    OpportunityNoteRead,
    OpportunityQaCitation,
    OpportunityQaRead,
    OpportunityQaRequest,
    OpportunityRead,
    OpportunityRevisionRead,
    OpportunitySemanticList,
    OpportunitySemanticMatch,
    OpportunityUpdate,
    OpportunityWorkflowUpdate,
    ScoreRead,
    TdrAnalysisRead,
)

# ── dashboard ──
from app.schemas.dashboard import (  # noqa: F401
    AdminMetricsRead,
    CohortBreakdownItem,
    DashboardBreakdownItem,
    DashboardDataCoverage,
    DashboardLastSweep,
    DashboardOpportunityItem,
    DashboardProfileSummary,
    DashboardSourceAlert,
    DashboardSummaryRead,
    HealthKpis,
    HealthRead,
    PipelineOpportunityItem,
    PipelineRead,
    RoiFacultyBreakdown,
    RoiFunderBreakdown,
    RoiStageCount,
    RoiSummaryRead,
    TriageOpportunityItem,
    TriageRead,
)

# ── alerts ──
from app.schemas.alerts import (  # noqa: F401
    AlertCreate,
    AlertRead,
    AlertTestRequest,
    AlertUpdate,
    AuditLogRead,
    RetryFailedAlertsResult,
    SavedSearchCreate,
    SavedSearchRead,
    SavedSearchUpdate,
)

# ── ai ──
from app.schemas.ai import (  # noqa: F401
    AiOpportunityExtract,
    AiTextRequest,
)

# ── report ──
from app.schemas.report import (  # noqa: F401
    ReportCreate,
    ReportRead,
    TaskRead,
)

# ── institutional intelligence suite ──
from app.schemas.intelligence import (  # noqa: F401
    AutoFetchDocumentItem,
    AutoFetchTdrRequest,
    AutoFetchTdrResult,
    BudgetLineItem,
    DeliverableItem,
    ExternalPartnerCreate,
    ExternalPartnerRead,
    ExternalPartnerUpdate,
    FacultyBulletinRequest,
    FacultyBulletinResult,
    InstitutionalAssetCreate,
    InstitutionalAssetRead,
    InstitutionalAssetUpdate,
    NetworkImportResult,
    NotificationItemRead,
    NotificationsFeedRead,
    PostAwardCreate,
    PostAwardRead,
    PostAwardUpdate,
    ProposalBudgetRead,
    ProposalBudgetUpsert,
    ProposalDraftRequest,
    ProposalDraftRead,
    ProposalDraftSection,
    QuickCaptureRequest,
    RecommendedGroupMatch,
    RecommendedPartnerMatch,
    RecommendedTeamRead,
    ReportShareLinkCreate,
    ReportShareLinkRead,
    ResearchGroupCreate,
    ResearchGroupRead,
    ResearchGroupUpdate,
    SelectorCandidateRead,
    SelectorDiagnosticRead,
    SelectorDiagnosticRequest,
    SsoConfigRead,
)
