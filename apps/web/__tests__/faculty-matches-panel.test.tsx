/**
 * T6 of odd/tasks/faculty-classification-llm.md (S4): the opportunity
 * workspace must not present an unverified machine assignment as fact.
 *
 * A match with status "suggested" is labelled as an unverified suggestion and
 * offers confirm/reject actions; "confirmed" and "rejected" render their own
 * state. Deciding a match refreshes the cached list without a full reload, a
 * failed request surfaces the existing toast, and the actions are disabled
 * while the request is in flight.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { type ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { OpportunityMatch } from "@/lib/types";

const mockOpportunityMatches = vi.fn();
const mockConfirmOpportunityMatch = vi.fn();
const mockRejectOpportunityMatch = vi.fn();
const mockRecomputeMatches = vi.fn();
const mockToastSuccess = vi.fn();
const mockToastError = vi.fn();

vi.mock("@/lib/api", () => ({
  api: {
    opportunityMatches: (...args: unknown[]) => mockOpportunityMatches(...args),
    confirmOpportunityMatch: (...args: unknown[]) => mockConfirmOpportunityMatch(...args),
    rejectOpportunityMatch: (...args: unknown[]) => mockRejectOpportunityMatch(...args),
    recomputeMatches: (...args: unknown[]) => mockRecomputeMatches(...args),
  },
}));

vi.mock("sonner", () => ({
  toast: {
    success: (...args: unknown[]) => mockToastSuccess(...args),
    error: (...args: unknown[]) => mockToastError(...args),
  },
}));

// Explicit lucide-react stubs (a Proxy mock of this module loops in vitest).
vi.mock("lucide-react", () => {
  const Stub: React.FC<{ className?: string }> = (props) => <svg data-testid="icon-stub" className={props.className} />;
  return {
    Check: Stub,
    CheckCircle2: Stub,
    X: Stub,
  };
});

function makeMatch(overrides: Partial<OpportunityMatch> = {}): OpportunityMatch {
  return {
    id: "match-1",
    opportunity_id: "opp-1",
    faculty_id: "fac-1",
    faculty_key: "ingenieria",
    faculty_name: "Facultad de Ingeniería",
    faculty_color: "#005652",
    axis_id: "axis-1",
    axis_key: "innovacion",
    axis_label: "Innovación y transferencia",
    embedding_score: 0.52,
    llm_score: null,
    final_score: 0.52,
    reasons: [],
    status: "suggested",
    verified_by: null,
    created_at: "2026-11-30T12:00:00Z",
    ...overrides,
  };
}

function makeWrapper() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0, retryDelay: 0 } },
  });
  function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
  }
  return Wrapper;
}

async function renderPanel(matches: OpportunityMatch[]) {
  mockOpportunityMatches.mockResolvedValue(matches);
  const { FacultyMatchesPanel } = await import("@/components/opportunities/FacultyMatchesPanel");
  render(<FacultyMatchesPanel opportunityId="opp-1" />, { wrapper: makeWrapper() });
  await screen.findByText(matches[0].faculty_name);
}

function buttonByName(name: RegExp): HTMLButtonElement {
  return screen.getByRole("button", { name }) as HTMLButtonElement;
}

beforeEach(() => {
  mockOpportunityMatches.mockReset();
  mockConfirmOpportunityMatch.mockReset();
  mockRejectOpportunityMatch.mockReset();
  mockRecomputeMatches.mockReset();
  mockToastSuccess.mockReset();
  mockToastError.mockReset();
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("FacultyMatchesPanel — suggestion labels", () => {
  it("labels a suggested match as an unverified suggestion and offers both actions", async () => {
    await renderPanel([makeMatch({ status: "suggested" })]);

    expect(screen.getByText("Sugerencia sin verificar")).toBeDefined();
    expect(buttonByName(/Confirmar la sugerencia de Facultad de Ingeniería/i)).toBeDefined();
    expect(buttonByName(/Rechazar la sugerencia de Facultad de Ingeniería/i)).toBeDefined();
  });

  it("renders the confirmed state and no confirm action for a confirmed match", async () => {
    await renderPanel([makeMatch({ status: "confirmed", verified_by: "user-1" })]);

    expect(screen.getByText("Confirmada")).toBeDefined();
    expect(screen.queryByText("Sugerencia sin verificar")).toBeNull();
    expect(screen.queryByRole("button", { name: /Confirmar la sugerencia/i })).toBeNull();
  });

  it("renders the rejected state for a rejected match", async () => {
    await renderPanel([makeMatch({ status: "rejected", verified_by: "user-1" })]);

    expect(screen.getByText("Rechazada")).toBeDefined();
    expect(screen.queryByText("Sugerencia sin verificar")).toBeNull();
    expect(screen.queryByRole("button", { name: /Rechazar la sugerencia/i })).toBeNull();
  });
});

describe("FacultyMatchesPanel — decisions", () => {
  it("confirms a suggestion and re-renders the refreshed badge without a reload", async () => {
    // First fetch: suggested. Refetch after the decision: confirmed.
    mockOpportunityMatches
      .mockResolvedValueOnce([makeMatch({ status: "suggested" })])
      .mockResolvedValue([makeMatch({ status: "confirmed", verified_by: "user-1" })]);
    mockConfirmOpportunityMatch.mockResolvedValue(makeMatch({ status: "confirmed", verified_by: "user-1" }));

    const { FacultyMatchesPanel } = await import("@/components/opportunities/FacultyMatchesPanel");
    render(<FacultyMatchesPanel opportunityId="opp-1" />, { wrapper: makeWrapper() });
    await screen.findByText("Sugerencia sin verificar");

    fireEvent.click(buttonByName(/Confirmar la sugerencia de Facultad de Ingeniería/i));

    await waitFor(() => expect(screen.getByText("Confirmada")).toBeDefined());
    expect(mockConfirmOpportunityMatch).toHaveBeenCalledWith("opp-1", "match-1");
    expect(mockToastSuccess).toHaveBeenCalledTimes(1);
    expect(mockToastError).not.toHaveBeenCalled();
  });

  it("rejects a suggestion and re-renders the refreshed badge", async () => {
    mockOpportunityMatches
      .mockResolvedValueOnce([makeMatch({ status: "suggested" })])
      .mockResolvedValue([makeMatch({ status: "rejected", verified_by: "user-1" })]);
    mockRejectOpportunityMatch.mockResolvedValue(makeMatch({ status: "rejected", verified_by: "user-1" }));

    const { FacultyMatchesPanel } = await import("@/components/opportunities/FacultyMatchesPanel");
    render(<FacultyMatchesPanel opportunityId="opp-1" />, { wrapper: makeWrapper() });
    await screen.findByText("Sugerencia sin verificar");

    fireEvent.click(buttonByName(/Rechazar la sugerencia de Facultad de Ingeniería/i));

    await waitFor(() => expect(screen.getByText("Rechazada")).toBeDefined());
    expect(mockRejectOpportunityMatch).toHaveBeenCalledWith("opp-1", "match-1");
    expect(mockToastError).not.toHaveBeenCalled();
  });
});

describe("FacultyMatchesPanel — preserved behaviour", () => {
  it("keeps the existing Recalcular action calling recomputeMatches", async () => {
    mockOpportunityMatches.mockResolvedValue([makeMatch({ status: "suggested" })]);
    mockRecomputeMatches.mockResolvedValue({ updated: 3 });

    const { FacultyMatchesPanel } = await import("@/components/opportunities/FacultyMatchesPanel");
    render(<FacultyMatchesPanel opportunityId="opp-1" />, { wrapper: makeWrapper() });
    await screen.findByText("Sugerencia sin verificar");

    fireEvent.click(screen.getByRole("button", { name: "Recalcular" }));

    await waitFor(() => expect(mockRecomputeMatches).toHaveBeenCalledWith("opp-1"));
    expect(mockToastSuccess).toHaveBeenCalledWith("Afinidad calculada (3 ejes/facultades)");
  });
});

describe("FacultyMatchesPanel — no dead ends", () => {
  it("shows the error toast and keeps the suggestion when the request fails", async () => {
    mockOpportunityMatches.mockResolvedValue([makeMatch({ status: "suggested" })]);
    mockConfirmOpportunityMatch.mockRejectedValue(new Error("No se pudo confirmar"));

    const { FacultyMatchesPanel } = await import("@/components/opportunities/FacultyMatchesPanel");
    render(<FacultyMatchesPanel opportunityId="opp-1" />, { wrapper: makeWrapper() });
    await screen.findByText("Sugerencia sin verificar");

    fireEvent.click(buttonByName(/Confirmar la sugerencia de Facultad de Ingeniería/i));

    await waitFor(() => expect(mockToastError).toHaveBeenCalledWith("No se pudo confirmar"));
    expect(screen.getByText("Sugerencia sin verificar")).toBeDefined();
    expect(buttonByName(/Confirmar la sugerencia de Facultad de Ingeniería/i).disabled).toBe(false);
  });

  it("disables both actions while the request is pending", async () => {
    mockOpportunityMatches.mockResolvedValue([makeMatch({ status: "suggested" })]);
    mockConfirmOpportunityMatch.mockReturnValue(new Promise(() => {}));

    const { FacultyMatchesPanel } = await import("@/components/opportunities/FacultyMatchesPanel");
    render(<FacultyMatchesPanel opportunityId="opp-1" />, { wrapper: makeWrapper() });
    await screen.findByText("Sugerencia sin verificar");

    fireEvent.click(buttonByName(/Confirmar la sugerencia de Facultad de Ingeniería/i));

    await waitFor(() =>
      expect(buttonByName(/Confirmar la sugerencia de Facultad de Ingeniería/i).disabled).toBe(true),
    );
    expect(buttonByName(/Rechazar la sugerencia de Facultad de Ingeniería/i).disabled).toBe(true);
  });
});
