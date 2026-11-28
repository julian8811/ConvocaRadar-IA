import type { QueryClient } from "@tanstack/react-query";

import { api } from "@/lib/api";

export const DASHBOARD_QUERY_KEYS = [
  ["dashboard-triage"],
  ["dashboard-pipeline"],
  ["dashboard-health"],
  ["dashboard-roi"],
] as const;

/** Invalidate every React Query cache entry backing the /dashboard panels. */
export function invalidateDashboardQueries(queryClient: QueryClient): Promise<void[]> {
  return Promise.all(
    DASHBOARD_QUERY_KEYS.map((queryKey) => queryClient.invalidateQueries({ queryKey })),
  );
}

/** Force an uncached server refresh of all dashboard zones. */
export async function forceRefreshDashboard(queryClient: QueryClient): Promise<void> {
  await Promise.all([
    queryClient.fetchQuery({
      queryKey: ["dashboard-health"],
      queryFn: () => api.dashboardHealth(true),
    }),
    queryClient.refetchQueries({ queryKey: ["dashboard-triage"] }),
    queryClient.refetchQueries({ queryKey: ["dashboard-pipeline"] }),
    queryClient.refetchQueries({ queryKey: ["dashboard-roi"] }),
  ]);
}
