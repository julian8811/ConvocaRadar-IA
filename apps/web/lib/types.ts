export type Opportunity = {
  id: string;
  source_id: string | null;
  title: string;
  entity: string;
  country: string;
  region: string | null;
  categories: string[];
  topics: string[];
  description: string;
  summary: string;
  status: "open" | "closed" | "closing_soon" | "unknown" | string;
  close_date: string | null;
  confidence_score?: number;
  open_date: string | null;
  funding_amount_value: number | null;
  funding_amount_currency: string | null;
  funding_amount_raw: string | null;
  official_url: string | null;
  application_url: string | null;
  language: string;
  eligible_applicants: string[];
  requirements: string[];
  documents_required: string[];
  evaluation_criteria: string[];
  restrictions: string[];
  risk_flags: string[];
  user_status: string;
  is_favorite: boolean;
  sector?: string | null;
  assigned_to_user_id?: string | null;
  lead_faculty_id?: string | null;
  awarded_amount?: number | null;
};

export type OpportunityDocument = {
  id: string;
  opportunity_id: string;
  file_name: string;
  file_type: string;
  file_url: string | null;
  storage_path: string | null;
  checksum: string | null;
  created_at: string;
};

export type OpportunityList = {
  items: Opportunity[];
  total: number;
  page: number;
  page_size: number;
};

export type OpportunitySemanticMatch = {
  opportunity: Opportunity;
  similarity: number;
};

export type OpportunitySemanticList = {
  query: string;
  items: OpportunitySemanticMatch[];
};

export type OpportunityScore = {
  id: string;
  opportunity_id: string;
  organization_id: string;
  score: number;
  priority: "high" | "medium" | "low" | "not_recommended" | string;
  reasons: string[];
  warnings: string[];
  calculated_at: string;
};

export type Source = {
  id: string;
  name: string;
  key: string;
  base_url: string;
  country: string;
  region: string;
  source_type: string;
  category: string[];
  enabled: boolean;
  scraping_frequency: string;
  last_run_at: string | null;
  last_success_at: string | null;
  last_error: string | null;
};

export type SourceHealth = {
  source_id: string;
  key: string;
  name: string;
  source_type: string;
  status: "healthy" | "degraded" | "failing" | "idle" | string;
  last_run_at: string | null;
  last_success_at: string | null;
  last_error: string | null;
  recent_runs: number;
  recent_failures: number;
  recent_items_found: number;
  recent_items_created: number;
  recent_items_updated: number;
  last_run_status: string | null;
  success_rate: number;
  failure_rate: number;
  average_items_found: number;
  last_run_duration_seconds: number | null;
  days_since_last_success: number | null;
  health_score: number;
  health_status: "healthy" | "stable" | "degraded" | "critical" | string;
  tier: string | null;
  auto_paused: boolean;
};

export type SourceRun = {
  id: string;
  source_id: string;
  status: string;
  started_at: string | null;
  finished_at: string | null;
  items_found: number;
  items_created: number;
  items_updated: number;
  items_failed: number;
  error_message: string | null;
  logs: Array<Record<string, unknown>>;
};

export type Report = {
  id: string;
  title: string;
  report_type: string;
  format: string;
  status: string;
  html_content: string;
  generated_at: string;
};

export type ReportFormat = "html" | "pdf" | "xlsx" | "csv";

export type Alert = {
  id: string;
  alert_type: string;
  channel: string;
  recipient: string;
  subject: string;
  message: string;
  status: string;
  scheduled_at: string | null;
  sent_at: string | null;
  created_at: string;
  faculty_id?: string | null;
};

export type Faculty = { id: string; key: string; name: string; slug: string; color: string; icon: string; description: string };
export type InstitutionalAxis = { id: string; key: string; label: string; description: string };
export type FacultyProfile = { id: string; faculty_id: string; axis_id: string; description: string; threshold: number; color: string; version: number; source_url: string | null };

export type AuditLog = {
  id: string;
  organization_id: string | null;
  user_id: string | null;
  action: string;
  resource_type: string;
  resource_id: string | null;
  created_at: string;
};

export type Task = {
  id: string;
  organization_id: string | null;
  source_run_id: string | null;
  task_type: string;
  provider: string;
  status: string;
  external_id: string | null;
  payload: Record<string, unknown>;
  result: Record<string, unknown>;
  error_message: string | null;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
};

export type SourceSweepResponse = {
  status: "started";
  task_id: string;
  sources: number;
  sources_due: number;
  sources_skipped: number;
};

export type SourceRunOverview = Task & {
  source_key: string;
  source_name: string;
  items_found: number;
  items_created: number;
  items_updated: number;
  items_failed: number;
  error_message: string | null;
  logs: Array<Record<string, unknown>>;
};

export type AdminMetrics = {
  active_sources: number;
  total_sources: number;
  degraded_sources: number;
  failing_sources: number;
  stale_sources: number;
  opportunities: number;
  open_opportunities: number;
  closing_soon_opportunities: number;
  embeddings_total: number;
  embeddings_missing: number;
  embeddings_coverage: number;
  failed_source_runs: number;
  failed_tasks: number;
  reports: number;
  pending_alerts: number;
  source_health_alerts: number;
  sent_alerts: number;
  audit_events: number;
};

export type DashboardBreakdownItem = {
  name: string;
  total: number;
};

export type DashboardOpportunityItem = {
  id: string;
  title: string;
  entity: string;
  country: string;
  status: string;
  close_date: string | null;
  funding_amount_raw: string | null;
  funding_amount_value: number | null;
  funding_amount_currency: string | null;
  score: number | null;
  priority: string | null;
  days_to_close: number | null;
};

export type DashboardSourceAlert = {
  source_id: string;
  name: string;
  status: "degraded" | "failing";
};

export type DashboardDataCoverage = {
  with_summary: number;
  with_amount: number;
  with_close_date: number;
  with_source: number;
  embeddings_coverage: number;
};

export type DashboardProfileSummary = {
  completeness: number;
  missing_fields: string[];
};

export type DashboardSummary = {
  total_opportunities: number;
  open_opportunities: number;
  closing_soon_opportunities: number;
  high_match_opportunities: number;
  top_scored: DashboardOpportunityItem[];
  closing_soon: DashboardOpportunityItem[];
  status_breakdown: DashboardBreakdownItem[];
  country_breakdown: DashboardBreakdownItem[];
  degraded_sources: number;
  failing_sources: number;
  source_alerts: DashboardSourceAlert[];
  data_coverage: DashboardDataCoverage;
  profile: DashboardProfileSummary;
};

/**
 * PR B-2 (dashboard-redesign): Triage zone payload.
 * Slim opportunity item used by /dashboard/triage (review queue + 7-day
 * closing window). The backend's TriageOpportunityItem excludes entity,
 * status, and close_date (which are too wide for the hero lane) and
 * adds source_key for traceability.
 */
export type TriageOpportunityItem = {
  id: string;
  title: string;
  country: string | null;
  currency: string | null;
  funding_amount: number | null;
  days_to_close: number | null;
  score: number | null;
  source_key: string | null;
};

export type TriageRead = {
  review_queue: TriageOpportunityItem[];
  closing_soon_7d: TriageOpportunityItem[];
};

/**
 * PR B-2 (dashboard-redesign): Pipeline zone payload.
 * Slim opportunity item used by /dashboard/pipeline (top_scored with
 * reasons + closing_soon countdown). Mirrors the backend's
 * PipelineOpportunityItem shape exactly.
 */
export type PipelineOpportunityItem = {
  id: string;
  title: string;
  country: string | null;
  currency: string | null;
  funding_amount: number | null;
  days_to_close: number | null;
  score: number | null;
  reasons: string[];
  source_key: string | null;
};

export type PipelineRead = {
  top_scored: PipelineOpportunityItem[];
  closing_soon: PipelineOpportunityItem[];
};

/**
 * PR B-2 (dashboard-redesign): Health zone payload.
 * Mirrors the backend's HealthRead shape. `data_coverage.embeddings_coverage`
 * is nullable (null when no opportunities exist; the frontend renders
 * "Sin datos aún" in that case).
 */
export type HealthKpis = {
  total: number;
  open: number;
  closing_soon: number;
  high_match: number;
};

export type DashboardLastSweep = {
  latest_run_at: string | null;
  sweep_task_id: string | null;
  sweep_status: string | null;
  sweep_started_at: string | null;
  sweep_finished_at: string | null;
  enabled_sources: number;
  latest_ok: number;
  latest_degraded: number;
  latest_failed: number;
  latest_never_run: number;
  runs_last_24h: number;
  items_created_24h: number;
  items_updated_24h: number;
};

export type HealthRead = {
  kpis: HealthKpis;
  status_breakdown: DashboardBreakdownItem[];
  country_breakdown: DashboardBreakdownItem[];
  data_coverage: DashboardDataCoverage;
  sources_health: SourceHealth[];
  failing_sources: number;
  degraded_sources: number;
  source_alerts: DashboardSourceAlert[];
  // Analytics charts (PR analytics-dashboard)
  score_distribution: DashboardBreakdownItem[];
  funding_ranges: DashboardBreakdownItem[];
  source_contribution: DashboardBreakdownItem[];
  opportunities_timeline: DashboardBreakdownItem[];
  category_distribution: DashboardBreakdownItem[];
  last_sweep?: DashboardLastSweep | null;
};

/**
 * PR B-2: Top-level KPI shape for the 4 cards demoted into the
 * <details> footer in the Triage zone (re-used by HealthZone
 * for the same 4-card strip). Kept separate from HealthKpis
 * (which uses short keys) for backward-compat with the legacy
 * DashboardSummary shape that the e2e + alias still emit.
 */

/**
 * PR B-2: "Mi cola de revisión" — items the consultor has marked as
 * review/kept. Reuses TriageOpportunityItem (same slim shape, sourced
 * from the user's review_queue slice on /dashboard/triage).
 */

export type Organization = {
  id: string;
  name: string;
  slug: string;
  type: string;
  country: string;
  website: string | null;
};

export type OrganizationProfile = {
  id: string;
  organization_id: string;
  description: string;
  country: string;
  regions_of_interest: string[];
  organization_type: string;
  areas_of_interest: string[];
  funding_types: string[];
  min_funding_amount: number | null;
  max_funding_amount: number | null;
  preferred_currencies: string[];
  eligible_international: boolean;
  languages: string[];
  has_research_groups: boolean;
  has_company_partners: boolean;
  has_university_partners: boolean;
  application_capacity: "low" | "medium" | "high";
};

export type OpportunityRevision = {
  id: string;
  opportunity_id: string;
  field: string;
  old_value: string | null;
  new_value: string | null;
  detected_at: string;
};

export type OpportunityMatch = {
  id: string;
  opportunity_id: string;
  faculty_id: string;
  faculty_key: string;
  faculty_name: string;
  faculty_color: string;
  axis_id: string;
  axis_key: string;
  axis_label: string;
  embedding_score: number;
  llm_score: number | null;
  final_score: number;
  reasons: string[] | Record<string, unknown>;
  // S4: only "confirmed" counts as a classification for consumers; a
  // "suggested" match is an unverified machine assignment.
  status: "suggested" | "confirmed" | "rejected";
  verified_by: string | null;
  created_at: string;
};

export type OpportunityCompareItem = {
  opportunity: Opportunity;
  latest_score: OpportunityScore | null;
  matches: OpportunityMatch[];
};

export type OpportunityNote = {
  id: string;
  organization_id: string;
  opportunity_id: string;
  author_user_id: string;
  author_name: string;
  author_email: string;
  content: string;
  mentions: string[];
  created_at: string;
};

export type ChecklistItem = {
  id: string;
  organization_id: string;
  opportunity_id: string;
  label: string;
  category: string;
  completed: boolean;
  document_id: string | null;
  completed_by: string | null;
  completed_at: string | null;
  created_at: string;
};

export type SavedSearch = {
  id: string;
  organization_id: string;
  user_id: string;
  faculty_id: string | null;
  name: string;
  filters: Record<string, unknown>;
  channel: string;
  webhook_url: string | null;
  recipient: string | null;
  frequency: string;
  enabled: boolean;
  last_notified_at: string | null;
  created_at: string;
};

export type OrgMember = {
  id: string;
  email: string;
  name: string;
  role: string;
  created_at: string;
};

export type EndorsementRequest = {
  id: string;
  organization_id: string;
  opportunity_id: string;
  opportunity_title: string;
  requester_user_id: string;
  requester_name: string;
  faculty_id: string | null;
  faculty_name: string | null;
  research_group: string;
  project_title: string;
  summary: string;
  requested_amount: number | null;
  status: "pending" | "in_review" | "approved" | "rejected" | string;
  reviewer_notes: string | null;
  reviewed_by: string | null;
  created_at: string;
  updated_at: string;
};

export type PipelineBoardItem = {
  id: string;
  title: string;
  entity: string;
  country: string;
  status: string;
  user_status: string;
  close_date: string | null;
  funding_amount_raw: string | null;
  funding_amount_value: number | null;
  awarded_amount: number | null;
  assigned_to_user_id: string | null;
  assigned_to_name: string | null;
  lead_faculty_id: string | null;
  lead_faculty_name: string | null;
  lead_faculty_color: string | null;
  checklist_done: number;
  checklist_total: number;
};

export type PipelineBoardColumn = {
  stage: string;
  label: string;
  items: PipelineBoardItem[];
  count: number;
};

export type PipelineBoardResponse = {
  columns: PipelineBoardColumn[];
  members: Array<{ id: string; name: string; email: string; role: string }>;
  faculties: Array<{ id: string; key: string; name: string; color: string }>;
};

export type CalendarEvent = {
  opportunity_id: string;
  title: string;
  entity: string;
  country: string;
  status: string;
  user_status: string;
  close_date: string;
  days_to_close: number;
  urgency: "closed" | "critical" | "soon" | "upcoming" | string;
  funding_amount_raw: string | null;
  funding_amount_value: number | null;
  official_url: string | null;
};

export type TdrAnalysis = {
  document_id: string;
  file_name: string;
  summary: string;
  eligible_expenses: string[];
  cofinancing_required: string | null;
  budget_caps: string[];
  incompatibilities: string[];
  evaluation_rubric: string[];
  key_dates: string[];
  text_length: number;
};

export type OpportunityQaCitation = {
  source: string;
  excerpt: string;
};

export type OpportunityQaResponse = {
  question: string;
  answer: string;
  grounded: boolean;
  citations: OpportunityQaCitation[];
};

export type EligibilityCheck = {
  verdict: "go" | "conditional" | "no_go" | string;
  verdict_label: string;
  score: number;
  matched_strengths: string[];
  partner_requirements: string[];
  blockers: string[];
  recommendations: string[];
};

export type RoiSummary = {
  total_active: number;
  tracked_count: number;
  submitted_count: number;
  won_count: number;
  conversion_rate: number;
  pipeline_potential_amount: number;
  awarded_total_amount: number;
  stage_funnel: Array<{ stage: string; label: string; count: number }>;
  by_faculty: Array<{
    faculty_id: string;
    faculty_name: string;
    matches_count: number;
    pipeline_count: number;
    awarded_amount: number;
  }>;
  top_funders: Array<{
    entity: string;
    count: number;
    total_potential_amount: number;
  }>;
  endorsement_counts: Record<string, number>;
  pending_backlog_count: number;
  short_summary_count: number;
};

export type QuarantineReport = {
  source_id: string;
  source_key: string;
  items: Array<Record<string, unknown>>;
};

export type ResearchGroup = {
  id: string;
  organization_id: string;
  faculty_id: string | null;
  name: string;
  colciencias_code: string | null;
  category: string;
  leader_name: string;
  leader_email: string;
  research_lines: string[];
  keywords: string[];
  gruplac_url: string | null;
  active: boolean;
  created_at: string;
  updated_at: string;
};

export type ExternalPartner = {
  id: string;
  organization_id: string;
  name: string;
  partner_type: "company" | "university" | "ngo" | "government" | "international" | "other" | string;
  country: string;
  sector: string;
  website: string | null;
  contact_name: string;
  contact_email: string;
  capabilities: string[];
  agreement_status: "active" | "mou" | "prospect" | "inactive" | string;
  notes: string;
  created_at: string;
  updated_at: string;
};

export type RecommendedTeam = {
  opportunity_id: string;
  recommended_groups: Array<{
    group: ResearchGroup;
    score: number;
    matched_terms: string[];
    rationale: string;
  }>;
  recommended_partners: Array<{
    partner: ExternalPartner;
    score: number;
    matched_terms: string[];
    rationale: string;
  }>;
  alliance_notes: string[];
};

export type AutoFetchTdrResult = {
  opportunity_id: string;
  scanned_urls: string[];
  discovered_pdf_urls: string[];
  downloaded: Array<{
    document_id: string;
    file_name: string;
    source_url: string;
    checksum: string;
    deduplicated: boolean;
    extracted_chars: number;
  }>;
  skipped: string[];
  analysis: TdrAnalysis | null;
};

export type BudgetLineItem = {
  rubro: string;
  description: string;
  requested_amount: number;
  cofinancing_cash: number;
  cofinancing_inkind: number;
};

export type ProposalBudget = {
  id: string;
  organization_id: string;
  opportunity_id: string;
  created_by: string | null;
  currency: string;
  total_requested: number;
  total_cofinancing_cash: number;
  total_cofinancing_inkind: number;
  total_project: number;
  cofinancing_ratio_pct: number;
  items: BudgetLineItem[];
  notes: string;
  created_at: string;
  updated_at: string;
};

export type InstitutionalAsset = {
  id: string;
  organization_id: string;
  faculty_id: string | null;
  asset_type: "laboratory" | "capacity" | "project" | "endorsement_template" | "indicator" | string;
  title: string;
  description: string;
  tags: string[];
  evidence_url: string | null;
  metrics: Record<string, unknown>;
  created_at: string;
  updated_at: string;
};

export type ProposalDraft = {
  opportunity_id: string;
  project_title: string;
  mode: "llm" | "deterministic" | string;
  markdown: string;
  sections: Array<{
    criterion: string;
    heading: string;
    content: string;
    supporting_assets: string[];
  }>;
  matched_groups: string[];
  matched_assets: string[];
};

export type SsoConfig = {
  enabled: boolean;
  provider: string;
  allowed_domains: string[];
  login_url: string | null;
};

export type ReportShareLink = {
  id: string;
  organization_id: string;
  report_id: string;
  token: string;
  label: string;
  expires_at: string | null;
  revoked: boolean;
  view_count: number;
  last_viewed_at: string | null;
  created_at: string;
  share_path: string;
};

export type FacultyBulletinResult = {
  report_id: string;
  title: string;
  faculty_id: string;
  faculty_name: string;
  opportunity_count: number;
  share_link: ReportShareLink | null;
};

export type SelectorDiagnostic = {
  source_id: string;
  tested_url: string;
  http_status: number | null;
  reachable: boolean;
  waf_suspected: boolean;
  diagnosis: string;
  current_selectors: Record<string, unknown>;
  candidates: Array<{
    selector: string;
    match_count: number;
    link_count: number;
    sample_titles: string[];
    confidence: number;
  }>;
  applied: boolean;
};

export type DeliverableItem = {
  title: string;
  due_date: string | null;
  status: "pending" | "in_progress" | "submitted" | "approved" | string;
  notes: string;
};

export type PostAwardRecord = {
  id: string;
  organization_id: string;
  opportunity_id: string | null;
  endorsement_request_id: string | null;
  project_title: string;
  outcome: "submitted" | "under_review" | "awarded" | "rejected" | "withdrawn" | string;
  awarded_amount: number | null;
  currency: string;
  submitted_at: string | null;
  decision_at: string | null;
  evaluator_feedback: string;
  lessons_learned: string;
  deliverables: DeliverableItem[];
  created_by: string | null;
  created_at: string;
  updated_at: string;
};

export type NotificationItem = {
  id: string;
  alert_type: string;
  subject: string;
  message: string;
  opportunity_id: string | null;
  status: string;
  created_at: string;
};

export type NotificationsFeed = {
  unread_count: number;
  items: NotificationItem[];
};

export type OrgMemberInviteResult = {
  member: OrgMember;
  temp_password: string | null;
  reset_url: string;
};

export type NetworkImportResult = {
  entity: string;
  created: number;
  skipped: number;
  errors: string[];
};
