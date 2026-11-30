import type {
  AdminMetrics,
  Alert,
  AuditLog,
  AutoFetchTdrResult,
  CalendarEvent,
  ChecklistItem,
  DashboardSummary,
  EligibilityCheck,
  EndorsementRequest,
  ExternalPartner,
  Faculty,
  FacultyBulletinResult,
  FacultyProfile,
  HealthRead,
  InstitutionalAsset,
  InstitutionalAxis,
  NetworkImportResult,
  NotificationsFeed,
  Opportunity,
  OpportunityCompareItem,
  OpportunityDocument,
  OpportunityList,
  OpportunityMatch,
  OpportunityNote,
  OpportunityQaResponse,
  OpportunityRevision,
  OpportunityScore,
  OpportunitySemanticList,
  OrgMemberInviteResult,
  OrgMember,
  PipelineBoardResponse,
  PipelineRead,
  PostAwardRecord,
  ProposalBudget,
  ProposalDraft,
  QuarantineReport,
  RecommendedTeam,
  Report,
  ReportShareLink,
  ResearchGroup,
  RoiSummary,
  SavedSearch,
  SelectorDiagnostic,
  Source,
  SourceHealth,
  SourceRunOverview,
  SourceRun,
  SourceSweepResponse,
  SsoConfig,
  Task,
  TdrAnalysis,
  TriageRead,
} from "@/lib/types";

export const API_URL =
  // Use || (not ??) so an empty-string env var triggers the fallback too.
  // Vercel allows setting an env var to "" without deleting it, and we don't
  // want a broken "" base URL to ship to production.
  process.env.NEXT_PUBLIC_API_URL?.replace(/\/$/, "") || getDefaultApiUrl();

/** SEC-1.5: cookie name. Must match the backend's TOKEN_COOKIE_NAME. */
export const TOKEN_COOKIE_NAME = "convocaradar_token";

/** SEC-1.5: legacy localStorage key used by pre-cookie clients. */
const LEGACY_TOKEN_STORAGE_KEY = "convocaradar_token";

/** SEC-1.5: request timeout — 12s per the spec. */
const REQUEST_TIMEOUT_MS = 12_000;

/**
 * T1 (runall-abort): the full-catalog sweep exceeds the 12s default, so
 * runAllSources() uses this long timeout instead — same override pattern
 * as login's 65s. The sweep continues server-side even if the client
 * aborts; progress is followed via the sweep Task (see sources page).
 */
export const RUN_ALL_TIMEOUT_MS = 120_000;

/** T1: friendly message shown when the run-all request itself aborts. */
export const RUN_ALL_ABORT_MESSAGE =
  "El barrido sigue ejecutándose en segundo plano; puedes seguir el progreso en esta página.";

/**
 * Single-source run: server-side scrapes take 30-90s+, so runSource()
 * uses this long timeout (matching the server per-source cap) instead of
 * the 12s default — same override pattern as runAllSources' 120s.
 */
export const RUN_SOURCE_TIMEOUT_MS = 180_000;

/** Friendly message shown when a single-source run request itself aborts. */
export const RUN_SOURCE_ABORT_MESSAGE =
  "La ejecución está tardando más de lo esperado; vuelve a consultar el resultado en unos momentos.";

/** T1: true for request aborts (DOM AbortError, cross-realm, or AbortError-shaped rejections).
 * Duck-types on `name` instead of `instanceof Error`: real browsers reject
 * fetch with a DOMException, which does NOT inherit from Error. */
export function isAbortError(error: unknown): boolean {
  return (
    typeof error === "object" &&
    error !== null &&
    "name" in error &&
    (error as { name?: unknown }).name === "AbortError"
  );
}

/**
 * Is the running environment "production"?
 *
 * SEC-1.5: the legacy localStorage Bearer fallback is ONLY allowed in
 * non-production. In production we never read localStorage — the cookie is
 * the sole auth path.
 */
function isProduction(): boolean {
  return process.env.NEXT_PUBLIC_ENV === "production";
}

function getDefaultApiUrl() {
  if (typeof window !== "undefined") {
    const isLocalhost = window.location.hostname === "localhost" || window.location.hostname === "127.0.0.1";
    if (isLocalhost) {
      return "http://127.0.0.1:8000/api/v1";
    }
  }
  // No production fallback — NEXT_PUBLIC_API_URL must be set explicitly.
  // This avoids deploying against a non-existent domain.
  return "";
}

/**
 * Read a legacy token from localStorage.
 *
 * SEC-1.5: in production this MUST return null — no localStorage reads.
 * In development it returns the stored token so pre-cookie clients can
 * keep using `Authorization: Bearer`.
 */
function readLegacyToken(): string | null {
  if (isProduction()) return null;
  if (typeof window === "undefined") return null;
  return window.localStorage.getItem(LEGACY_TOKEN_STORAGE_KEY);
}

/**
 * Legacy `getToken` helper kept for backward compatibility with code that
 * imported it. Reads from localStorage in dev, returns null in production.
 */
export function getToken(): string | null {
  return readLegacyToken();
}

/**
 * Legacy `setToken` — kept so existing imports don't break. The cookie is
 * the real auth path now; this just mirrors the value to localStorage in
 * non-production for the legacy Bearer fallback to keep working.
 */
export function setToken(token: string): void {
  if (isProduction()) return;
  if (typeof window === "undefined") return;
  window.localStorage.setItem(LEGACY_TOKEN_STORAGE_KEY, token);
}

/**
 * Legacy `clearToken` — kept so existing imports don't break. Clears the
 * localStorage mirror in non-production.
 */
export function clearToken(): void {
  if (isProduction()) return;
  if (typeof window === "undefined") return;
  window.localStorage.removeItem(LEGACY_TOKEN_STORAGE_KEY);
}

function handleUnauthorized(path: string) {
  if (typeof window === "undefined" || path.startsWith("/auth/")) return;
  clearToken();
  if (window.location.pathname !== "/login") {
    window.location.replace("/login");
  }
}

/**
 * SEC-1.5: wrap fetch with an AbortController that fires after 12s.
 * Exposed for testing — production code uses the `api` object below.
 */
/** Optional retry delay for hosts that deliberately suspend idle services. */
const RETRY_DELAYS_MS = process.env.NEXT_PUBLIC_ENABLE_WAKE_RETRIES === "true"
  ? [3_000, 8_000, 15_000, 25_000]
  : [];

/**
 * Extract a human-readable message from an error response body. FastAPI
 * returns `{"detail": "string"}` for most errors, but some endpoints (e.g.
 * POST /sources/{id}/run 409s) return `{"detail": {"reason": ..., "message":
 * ...}}`. Stringifying that object yields "[object Object]" in toasts, so
 * prefer the nested message, then a JSON fallback.
 */
export function readableDetail(body: unknown, fallback: string): string {
  const detail = (body as { detail?: unknown } | null)?.detail;
  if (typeof detail === "string" && detail) return detail;
  if (detail && typeof detail === "object") {
    const message = (detail as { message?: unknown }).message;
    if (typeof message === "string" && message) return message;
    try {
      return JSON.stringify(detail);
    } catch {
      return fallback;
    }
  }
  return fallback;
}

export async function request<T>(path: string, init: RequestInit = {}, timeoutMs: number = REQUEST_TIMEOUT_MS): Promise<T> {
  const lastError: Error[] = [];

  for (let attempt = 0; attempt <= RETRY_DELAYS_MS.length; attempt++) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), timeoutMs);

    // CSRF protection: custom header triggers a CORS preflight that checks
    // the origin against the server's allowlist. The server rejects state-
    // changing requests (POST/PUT/PATCH/DELETE) without this header.
    // Legacy Bearer fallback: only in non-production, only if a token is in
    // localStorage. In production this is always null.
    const legacyToken = readLegacyToken();
    const headers: Record<string, string> = {
      "Content-Type": "application/json",
      "X-CSRF-Protection": "1",
      ...(init.headers as Record<string, string> | undefined),
    };
    if (legacyToken) {
      headers["Authorization"] = `Bearer ${legacyToken}`;
    }

    try {
      const response = await fetch(`${API_URL}${path}`, {
        ...init,
        cache: "no-store",
        signal: controller.signal,
        credentials: "include",
        headers,
      });
      if (!response.ok) {
        const body = await response.json().catch(() => ({ detail: response.statusText }));
        if (response.status === 401) {
          if (path.startsWith("/auth/")) {
            throw new Error(body.detail ?? "Credenciales inválidas");
          }
          handleUnauthorized(path);
          throw new Error("Sesión expirada. Redirigiendo al inicio de sesión.");
        }
        throw new Error(readableDetail(body, "Request failed"));
      }
      if (response.status === 204) return undefined as T;
      return response.json() as Promise<T>;
    } catch (err) {
      const isServerWaking =
        err instanceof TypeError && (err.message === "Failed to fetch" || err.message.includes("TypeError"))
        || err instanceof DOMException && err.name === "AbortError";
      if (!isServerWaking || attempt >= RETRY_DELAYS_MS.length) {
        throw err;
      }
      lastError.push(err as Error);
      // Server is waking up (Render free tier), wait and retry
      await new Promise((r) => setTimeout(r, RETRY_DELAYS_MS[attempt]));
    } finally {
      clearTimeout(timeout);
    }
  }

  throw lastError[lastError.length - 1] ?? new Error("Request failed after retries");
}

function filenameFromDisposition(disposition: string | null, fallback: string) {
  if (!disposition) return fallback;
  const match = disposition.match(/filename="([^";]+)"/i);
  return match?.[1] ?? fallback;
}

export async function downloadReport(report: Report) {
  const legacyToken = readLegacyToken();
  const headers: Record<string, string> = {};
  if (legacyToken) {
    headers["Authorization"] = `Bearer ${legacyToken}`;
  }
  const response = await fetch(`${API_URL}/reports/${report.id}/download`, {
    credentials: "include",
    headers,
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(body.detail ?? "Download failed");
  }
  const blob = await response.blob();
  const url = window.URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filenameFromDisposition(response.headers.get("content-disposition"), `convocaradar-${report.id}.${report.format}`);
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.URL.revokeObjectURL(url);
}

export async function uploadOpportunityDocument(opportunityId: string, file: File) {
  const form = new FormData();
  form.append("file", file);
  const response = await fetch(`${API_URL}/opportunities/${opportunityId}/documents`, {
    method: "POST",
    credentials: "include",
    body: form,
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(body.detail ?? "Upload failed");
  }
  return response.json() as Promise<OpportunityDocument>;
}

export async function downloadOpportunityDocument(doc: OpportunityDocument) {
  const response = await fetch(`${API_URL}/opportunity-documents/${doc.id}/download`, {
    credentials: "include",
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(body.detail ?? "Download failed");
  }
  const blob = await response.blob();
  const url = window.URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = doc.file_name;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.URL.revokeObjectURL(url);
}

export async function downloadFromApi(path: string, fallbackFilename: string) {
  const legacyToken = readLegacyToken();
  const headers: Record<string, string> = {};
  if (legacyToken) {
    headers["Authorization"] = `Bearer ${legacyToken}`;
  }
  const response = await fetch(`${API_URL}${path}`, {
    credentials: "include",
    headers,
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(readableDetail(body, "Download failed"));
  }
  const blob = await response.blob();
  const url = window.URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filenameFromDisposition(response.headers.get("content-disposition"), fallbackFilename);
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.URL.revokeObjectURL(url);
}

export const api = {
  login: (email: string, password: string) =>
    // SEC-RENDER-STARTUP: Render free tier cold-starts in 30-60s. Use 65s
    // timeout so the first request after idle doesn't get aborted before
    // the server wakes up. The retry mechanism in request() handles
    // additional connection errors during wake-up.
    request<{ access_token: string }>("/auth/login", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    }, 65_000),
  register: (payload: Record<string, unknown>) =>
    // Same cold-start concern as login.
    request<{ access_token: string }>("/auth/register", { method: "POST", body: JSON.stringify(payload) }, 65_000),
  logout: () => request<{ detail: string }>("/auth/logout", { method: "POST" }),
  me: () => request<{ name: string; email: string; role: string }>("/me", {}, 30_000),
  // PR B-2 (dashboard-redesign): the new 3-zone endpoints. Each zone
  // (Triage / Pipeline / Health) calls its own endpoint independently
  // so a slow endpoint cannot block the others. dashboardSummary
  // remains as a thin merged alias for the e2e and any external
  // clients that still depend on the legacy shape.
  dashboardTriage: () => request<TriageRead>("/dashboard/triage"),
  dashboardPipeline: () => request<PipelineRead>("/dashboard/pipeline"),
  // Health endpoint can be slow during background sweeps (201 sources).
  // Use a 45s timeout instead of the default 12s.
  dashboardHealth: (refresh = false) =>
    request<HealthRead>(refresh ? "/dashboard/health?refresh=true" : "/dashboard/health", {}, 45_000),
  dashboardSummary: () => request<DashboardSummary>("/dashboard/summary"),
  organization: () => request<{ name: string; country: string; type: string }>("/organizations/current"),
  profile: () => request<Record<string, unknown>>("/organizations/current/profile"),
  updateProfile: (payload: Record<string, unknown>) =>
    request<Record<string, unknown>>("/organizations/current/profile", { method: "PUT", body: JSON.stringify(payload) }),
  opportunities: (query = "") => {
    const normalized = query && !query.startsWith("?") ? `?${query}` : query;
    return request<OpportunityList>(`/opportunities${normalized}`);
  },
  semanticSearch: (query: string, limit = 12) =>
    request<OpportunitySemanticList>(
      `/opportunities/semantic-search?query=${encodeURIComponent(query)}&limit=${limit}`,
    ),
  opportunity: (id: string) => request<Opportunity>(`/opportunities/${id}`),
  favorite: (id: string) => request(`/opportunities/${id}/favorite`, { method: "POST" }),
  unfavorite: (id: string) => request(`/opportunities/${id}/favorite`, { method: "DELETE" }),
  setOpportunityStatus: (id: string, status: string) =>
    request(`/opportunities/${id}/status?status=${encodeURIComponent(status)}`, { method: "POST" }),
  scores: (id: string) => request<OpportunityScore[]>(`/opportunities/${id}/scores`),
  score: (id: string) => request<OpportunityScore>(`/opportunities/${id}/scores`, { method: "POST" }),
  opportunityDocuments: (id: string) => request<OpportunityDocument[]>(`/opportunities/${id}/documents`),
  deleteOpportunityDocument: (id: string) => request(`/opportunity-documents/${id}`, { method: "DELETE" }),
  sources: () => request<Source[]>("/sources"),
  sourceHealth: () => request<SourceHealth[]>("/sources/health"),
  createSource: (payload: Record<string, unknown>) =>
    request<Source>("/sources", { method: "POST", body: JSON.stringify(payload) }),
  runSource: (id: string) =>
    // Single scrapes run 30-90s+ server-side — never use the 12s default
    // here or the UI reports an abort for a run that is still working.
    request<SourceRun>(`/sources/${id}/run`, { method: "POST" }, RUN_SOURCE_TIMEOUT_MS),
  runAllSources: () =>
    // T1 (runall-abort): the sweep runs minutes server-side — never use the
    // 12s default here or the UI reports an abort for a sweep that started.
    request<SourceSweepResponse>("/sources/run-all?force=true", { method: "POST" }, RUN_ALL_TIMEOUT_MS),
  sourceRuns: (id: string) => request<SourceRun[]>(`/sources/${id}/runs`),
  reports: () => request<Report[]>("/reports"),
  createReport: (payload: Record<string, unknown>) =>
    request<Report>("/reports", { method: "POST", body: JSON.stringify(payload) }, 60_000),
  regenerateReport: (id: string) => request<Report>(`/reports/${id}/regenerate`, { method: "POST" }, 60_000),
  deleteReport: (id: string) => request(`/reports/${id}`, { method: "DELETE" }),
  alerts: (faculty?: string) => {
    const qs = faculty ? `?faculty=${encodeURIComponent(faculty)}` : "";
    return request<Alert[]>(`/alerts${qs}`);
  },
  alertsCount: () => request<{pending: number}>("/alerts/count"),
  createAlert: (payload: Record<string, unknown>) =>
    request<Alert>("/alerts", { method: "POST", body: JSON.stringify(payload) }),
  generateAlerts: () => request<Alert[]>("/alerts/generate", { method: "POST" }),
  updateAlert: (id: string, payload: Record<string, unknown>) =>
    request<Alert>(`/alerts/${id}`, { method: "PATCH", body: JSON.stringify(payload) }),
  sendAlert: (id: string) => request<Alert>(`/alerts/${id}/send`, { method: "POST" }),
  deleteAlert: (id: string) => request(`/alerts/${id}`, { method: "DELETE" }),
  deleteAllAlerts: () => request<{ deleted_count: number }>("/alerts", { method: "DELETE" }),
  testAlert: (recipient: string) =>
    request<Alert>("/alerts/test", { method: "POST", body: JSON.stringify({ recipient }) }),
  faculties: () => request<{ faculties: Faculty[] }>("/faculties"),
  axes: () => request<{ axes: InstitutionalAxis[] }>("/axes"),
  facultyProfiles: () => request<FacultyProfile[]>("/faculty-profiles"),
  facultyMatrix: () => request<{ cells: { faculty_id: string; axis_id: string; count: number }[]; total: number }>("/faculties/matrix"),
  updateFacultyProfile: (id: string, payload: Record<string, unknown>) => request<FacultyProfile>(`/faculty-profiles/${id}`, { method: "PUT", body: JSON.stringify(payload) }),
  recomputeMatches: (id: string) => request<{ updated: number }>(`/opportunities/${id}/matches/recompute`, { method: "POST" }),
  auditLogs: () => request<AuditLog[]>("/admin/audit-logs"),
  sourceRunsOverview: () => request<SourceRunOverview[]>("/admin/source-runs"),
  adminMetrics: () => request<AdminMetrics>("/admin/metrics"),
  retryDegradedSources: () =>
    request<{ sources_checked: number; scheduled: number; skipped: number }>("/admin/sources/retry-degraded", { method: "POST" }),
  bootstrapData: () => request<Record<string, string | number>>("/admin/bootstrap-data", { method: "POST" }),
  summarizeAllOpportunities: (limit = 10) =>
    request<{ processed: number; summarized: number }>(
      `/admin/opportunities/summarize-all?limit=${limit}`,
      { method: "POST" },
    ),
  scoreAllOpportunities: (limit = 10) =>
    request<{ processed: number; scored: number }>(
      `/admin/opportunities/score-all?limit=${limit}`,
      { method: "POST" },
    ),
  sendWeeklyDigest: () =>
    request<{ delivered: boolean; opportunities: number }>("/admin/alerts/send-digest", { method: "POST" }),
  tasks: () => request<Task[]>("/tasks"),
  task: (id: string) => request<Task>(`/tasks/${id}`),
  // Wave 1–3 endpoints
  reanalyzeOpportunity: (id: string, force = true) =>
    request<Opportunity>(`/opportunities/${id}/reanalyze?force=${force}`, { method: "POST" }, 45_000),
  checkOpportunityUrls: (id: string) =>
    request<{ official_url: boolean; application_url: boolean }>(`/opportunities/${id}/url-check`),
  opportunityRevisions: (id: string) =>
    request<OpportunityRevision[]>(`/opportunities/${id}/revisions`),
  opportunityMatches: (id: string) =>
    request<OpportunityMatch[]>(`/opportunities/${id}/matches`),
  confirmOpportunityMatch: (opportunityId: string, matchId: string) =>
    request<OpportunityMatch>(`/opportunities/${opportunityId}/matches/${matchId}/confirm`, {
      method: "POST",
    }),
  rejectOpportunityMatch: (opportunityId: string, matchId: string) =>
    request<OpportunityMatch>(`/opportunities/${opportunityId}/matches/${matchId}/reject`, {
      method: "POST",
    }),
  runFacultyMatchesBatch: (limit = 100) =>
    request<{ processed: number; matches: number; alerts_created: number }>(
      `/faculties/matches/run-batch?limit=${limit}`,
      { method: "POST" },
      60_000,
    ),
  compareOpportunities: (ids: string[]) =>
    request<OpportunityCompareItem[]>(`/opportunities/compare?ids=${encodeURIComponent(ids.join(","))}`),
  updateWorkflow: (id: string, payload: Record<string, unknown>) =>
    request<Opportunity>(`/opportunities/${id}/workflow`, { method: "PATCH", body: JSON.stringify(payload) }),
  pipelineBoard: (query = "") => {
    const normalized = query && !query.startsWith("?") ? `?${query}` : query;
    return request<PipelineBoardResponse>(`/pipeline/board${normalized}`);
  },
  checklist: (opportunityId: string) =>
    request<ChecklistItem[]>(`/opportunities/${opportunityId}/checklist`),
  createChecklistItem: (opportunityId: string, payload: { label: string; category?: string }) =>
    request<ChecklistItem>(`/opportunities/${opportunityId}/checklist`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  updateChecklistItem: (opportunityId: string, itemId: string, payload: Record<string, unknown>) =>
    request<ChecklistItem>(`/opportunities/${opportunityId}/checklist/${itemId}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  deleteChecklistItem: (opportunityId: string, itemId: string) =>
    request(`/opportunities/${opportunityId}/checklist/${itemId}`, { method: "DELETE" }),
  notes: (opportunityId: string) =>
    request<OpportunityNote[]>(`/opportunities/${opportunityId}/notes`),
  createNote: (opportunityId: string, content: string) =>
    request<OpportunityNote>(`/opportunities/${opportunityId}/notes`, {
      method: "POST",
      body: JSON.stringify({ content }),
    }),
  deleteNote: (opportunityId: string, noteId: string) =>
    request(`/opportunities/${opportunityId}/notes/${noteId}`, { method: "DELETE" }),
  orgMembers: () => request<OrgMember[]>("/organizations/current/members"),
  updateMemberRole: (memberId: string, role: string) =>
    request<OrgMember>(`/organizations/current/members/${memberId}/role`, {
      method: "PATCH",
      body: JSON.stringify({ role }),
    }),
  endorsements: (status?: string) => {
    const qs = status ? `?status=${encodeURIComponent(status)}` : "";
    return request<EndorsementRequest[]>(`/endorsements${qs}`);
  },
  createEndorsement: (opportunityId: string, payload: Record<string, unknown>) =>
    request<EndorsementRequest>(`/opportunities/${opportunityId}/endorsements`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  reviewEndorsement: (requestId: string, payload: { status: string; reviewer_notes?: string }) =>
    request<EndorsementRequest>(`/endorsements/${requestId}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  calendarEvents: (month?: string) => {
    const qs = month ? `?month=${encodeURIComponent(month)}` : "";
    return request<CalendarEvent[]>(`/calendar/events${qs}`);
  },
  analyzeDocument: (opportunityId: string, documentId: string) =>
    request<TdrAnalysis>(`/opportunities/${opportunityId}/documents/${documentId}/analyze`, {
      method: "POST",
    }),
  askOpportunityQa: (opportunityId: string, question: string) =>
    request<OpportunityQaResponse>(`/opportunities/${opportunityId}/qa`, {
      method: "POST",
      body: JSON.stringify({ question }),
    }),
  eligibilityCheck: (opportunityId: string) =>
    request<EligibilityCheck>(`/opportunities/${opportunityId}/eligibility-check`, { method: "POST" }),
  dashboardRoi: () => request<RoiSummary>("/dashboard/roi", {}, 30_000),
  generateDeadlineAlerts: () => request<Alert[]>("/alerts/generate-deadlines", { method: "POST" }),
  retryFailedAlerts: () =>
    request<{ retried: number; sent: number; failed: number }>("/alerts/retry-failed", { method: "POST" }),
  savedSearches: () => request<SavedSearch[]>("/saved-searches"),
  createSavedSearch: (payload: Record<string, unknown>) =>
    request<SavedSearch>("/saved-searches", { method: "POST", body: JSON.stringify(payload) }),
  updateSavedSearch: (id: string, payload: Record<string, unknown>) =>
    request<SavedSearch>(`/saved-searches/${id}`, { method: "PATCH", body: JSON.stringify(payload) }),
  deleteSavedSearch: (id: string) => request(`/saved-searches/${id}`, { method: "DELETE" }),
  runSavedSearch: (id: string) => request<Alert[]>(`/saved-searches/${id}/run`, { method: "POST" }),
  sourceQuarantine: (sourceId: string) => request<QuarantineReport>(`/sources/${sourceId}/quarantine`),
  deduplicateOpportunities: () =>
    request<Record<string, number>>("/admin/opportunities/deduplicate", { method: "POST" }),
  backfillCloseDates: (limit = 500) =>
    request<Record<string, number>>(`/admin/opportunities/backfill-close-dates?limit=${limit}`, { method: "POST" }),
  backfillFunding: (limit = 500) =>
    request<Record<string, number>>(`/admin/opportunities/backfill-funding?limit=${limit}`, { method: "POST" }),
  enrichSpanishSummaries: (limit = 100) =>
    request<{ inspected: number; updated: number; dry_run: boolean }>(
      `/admin/opportunities/enrich-spanish?limit=${limit}`,
      { method: "POST" },
    ),
  ssoConfig: () => request<SsoConfig>("/auth/sso/config"),
  researchGroups: (facultyId?: string) => {
    const qs = facultyId ? `?faculty_id=${encodeURIComponent(facultyId)}` : "";
    return request<ResearchGroup[]>(`/research-groups${qs}`);
  },
  createResearchGroup: (payload: Record<string, unknown>) =>
    request<ResearchGroup>("/research-groups", { method: "POST", body: JSON.stringify(payload) }),
  updateResearchGroup: (id: string, payload: Record<string, unknown>) =>
    request<ResearchGroup>(`/research-groups/${id}`, { method: "PATCH", body: JSON.stringify(payload) }),
  deleteResearchGroup: (id: string) => request(`/research-groups/${id}`, { method: "DELETE" }),
  externalPartners: (partnerType?: string) => {
    const qs = partnerType ? `?partner_type=${encodeURIComponent(partnerType)}` : "";
    return request<ExternalPartner[]>(`/external-partners${qs}`);
  },
  createExternalPartner: (payload: Record<string, unknown>) =>
    request<ExternalPartner>("/external-partners", { method: "POST", body: JSON.stringify(payload) }),
  updateExternalPartner: (id: string, payload: Record<string, unknown>) =>
    request<ExternalPartner>(`/external-partners/${id}`, { method: "PATCH", body: JSON.stringify(payload) }),
  deleteExternalPartner: (id: string) => request(`/external-partners/${id}`, { method: "DELETE" }),
  institutionalAssets: (assetType?: string) => {
    const qs = assetType ? `?asset_type=${encodeURIComponent(assetType)}` : "";
    return request<InstitutionalAsset[]>(`/institutional-assets${qs}`);
  },
  createInstitutionalAsset: (payload: Record<string, unknown>) =>
    request<InstitutionalAsset>("/institutional-assets", { method: "POST", body: JSON.stringify(payload) }),
  updateInstitutionalAsset: (id: string, payload: Record<string, unknown>) =>
    request<InstitutionalAsset>(`/institutional-assets/${id}`, { method: "PATCH", body: JSON.stringify(payload) }),
  deleteInstitutionalAsset: (id: string) => request(`/institutional-assets/${id}`, { method: "DELETE" }),
  recommendedTeam: (opportunityId: string) =>
    request<RecommendedTeam>(`/opportunities/${opportunityId}/recommended-team`),
  autoFetchTdr: (opportunityId: string, payload: { max_files?: number; run_analysis?: boolean } = {}) =>
    request<AutoFetchTdrResult>(`/opportunities/${opportunityId}/documents/auto-fetch`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  opportunityBudget: (opportunityId: string) =>
    request<ProposalBudget>(`/opportunities/${opportunityId}/budget`),
  saveOpportunityBudget: (opportunityId: string, payload: Record<string, unknown>) =>
    request<ProposalBudget>(`/opportunities/${opportunityId}/budget`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  proposalDraft: (opportunityId: string, payload: Record<string, unknown> = {}) =>
    request<ProposalDraft>(`/opportunities/${opportunityId}/proposal-draft`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  quickCaptureOpportunity: (payload: {
    url?: string;
    raw_text?: string;
    title?: string;
    entity?: string;
    country?: string;
    category?: string;
  }) =>
    request<Opportunity>("/opportunities/quick-capture", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  createFacultyBulletin: (payload: {
    faculty_id: string;
    title?: string;
    limit?: number;
    create_share_link?: boolean;
    expires_in_days?: number;
  }) =>
    request<FacultyBulletinResult>("/reports/faculty-bulletin", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  reportShareLinks: (reportId: string) =>
    request<ReportShareLink[]>(`/reports/${reportId}/share-links`),
  createReportShareLink: (reportId: string, payload: { label?: string; expires_in_days?: number } = {}) =>
    request<ReportShareLink>(`/reports/${reportId}/share-links`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  revokeReportShareLink: (linkId: string) =>
    request(`/reports/share-links/${linkId}`, { method: "DELETE" }),
  diagnoseSourceSelectors: (sourceId: string, payload: { url?: string; apply?: boolean } = {}) =>
    request<SelectorDiagnostic>(`/sources/${sourceId}/diagnose-selectors`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  postAwardRecords: (outcome?: string) => {
    const qs = outcome ? `?outcome=${encodeURIComponent(outcome)}` : "";
    return request<PostAwardRecord[]>(`/post-award${qs}`);
  },
  opportunityPostAward: (opportunityId: string) =>
    request<PostAwardRecord[]>(`/opportunities/${opportunityId}/post-award`),
  createPostAward: (payload: Record<string, unknown>) =>
    request<PostAwardRecord>("/post-award", { method: "POST", body: JSON.stringify(payload) }),
  updatePostAward: (id: string, payload: Record<string, unknown>) =>
    request<PostAwardRecord>(`/post-award/${id}`, { method: "PATCH", body: JSON.stringify(payload) }),
  deletePostAward: (id: string) => request(`/post-award/${id}`, { method: "DELETE" }),
  notifications: (limit = 20) => request<NotificationsFeed>(`/notifications?limit=${limit}`),
  markNotificationRead: (alertId: string) =>
    request<{ ok: boolean }>(`/notifications/${alertId}/read`, { method: "POST" }),
  updateOrganization: (payload: Record<string, unknown>) =>
    request("/organizations/current", { method: "PATCH", body: JSON.stringify(payload) }),
  changePassword: (currentPassword: string, newPassword: string) =>
    request("/auth/change-password", {
      method: "POST",
      body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
    }),
  inviteOrgMember: (payload: { email: string; name: string; role: string; password?: string }) =>
    request<OrgMemberInviteResult>("/organizations/current/members", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  generateMemberResetLink: (memberId: string) =>
    request<{ member_id: string; reset_url: string }>(`/organizations/current/members/${memberId}/reset-link`, {
      method: "POST",
    }),
  deleteOrgMember: (memberId: string) =>
    request(`/organizations/current/members/${memberId}`, { method: "DELETE" }),
  updateOpportunity: (id: string, payload: Record<string, unknown>) =>
    request<Opportunity>(`/opportunities/${id}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
};

export async function downloadProposalDraftDocx(opportunityId: string, payload: Record<string, unknown>) {
  const response = await fetch(`${API_URL}/opportunities/${opportunityId}/proposal-draft`, {
    method: "POST",
    credentials: "include",
    headers: {
      "Content-Type": "application/json",
      "X-CSRF-Protection": "1",
    },
    body: JSON.stringify({ ...payload, format: "docx" }),
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(body.detail ?? "No se pudo generar el Word (.docx)");
  }
  const blob = await response.blob();
  const url = window.URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = `borrador-propuesta-${opportunityId.slice(0, 8)}.docx`;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.URL.revokeObjectURL(url);
}

export async function uploadNetworkImport(entity: "groups" | "partners" | "assets", file: File) {
  const form = new FormData();
  form.append("file", file);
  const response = await fetch(`${API_URL}/network/import?entity=${encodeURIComponent(entity)}`, {
    method: "POST",
    credentials: "include",
    headers: { "X-CSRF-Protection": "1" },
    body: form,
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(body.detail ?? "Importación fallida");
  }
  return response.json() as Promise<NetworkImportResult>;
}
