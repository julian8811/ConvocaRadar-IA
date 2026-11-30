"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, CheckCircle2, X } from "lucide-react";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { api } from "@/lib/api";
import { invalidateDashboardQueries } from "@/lib/dashboard-refresh";
import type { OpportunityMatch } from "@/lib/types";

/**
 * S4: a match born from the classifier is a `suggested` machine assignment,
 * not a fact. Only `confirmed` counts as a classification for consumers, so
 * the workspace labels every suggestion and lets a person confirm or reject it.
 */
const statusVocabulary: Record<OpportunityMatch["status"], { label: string; tone: string }> = {
  suggested: { label: "Sugerencia sin verificar", tone: "low" },
  confirmed: { label: "Confirmada", tone: "open" },
  rejected: { label: "Rechazada", tone: "not_recommended" },
};

export function FacultyMatchesPanel({ opportunityId }: { opportunityId: string }) {
  const queryClient = useQueryClient();
  const matchesKey = ["opportunity-matches", opportunityId];

  const matches = useQuery({
    queryKey: matchesKey,
    queryFn: () => api.opportunityMatches(opportunityId),
  });

  const recomputeMatches = useMutation({
    mutationFn: () => api.recomputeMatches(opportunityId),
    onSuccess: (res) => {
      toast.success(`Afinidad calculada (${res.updated} ejes/facultades)`);
      void queryClient.invalidateQueries({ queryKey: matchesKey });
      void invalidateDashboardQueries(queryClient);
    },
    onError: (err) => toast.error(err instanceof Error ? err.message : "No se pudo calcular la afinidad"),
  });

  // The API returns the updated match, but the cached list is refreshed the
  // same way "Recalcular" does it so the badge re-renders from server state.
  const decideMatch = useMutation({
    mutationFn: ({ matchId, status }: { matchId: string; status: "confirmed" | "rejected" }) =>
      status === "confirmed"
        ? api.confirmOpportunityMatch(opportunityId, matchId)
        : api.rejectOpportunityMatch(opportunityId, matchId),
    onSuccess: (updated) => {
      toast.success(updated.status === "confirmed" ? "Sugerencia confirmada" : "Sugerencia rechazada");
      void queryClient.invalidateQueries({ queryKey: matchesKey });
      void invalidateDashboardQueries(queryClient);
    },
    onError: (err) => toast.error(err instanceof Error ? err.message : "No se pudo registrar la decisión"),
  });

  return (
    <Card>
      <CardHeader className="flex flex-row items-center justify-between border-b border-slate-200 pb-3 dark:border-slate-700">
        <CardTitle className="flex items-center gap-2 text-base">
          <CheckCircle2 className="h-4 w-4 text-[#005652]" /> Afinidad por facultad y eje Colmayor
        </CardTitle>
        <Button size="sm" variant="outline" onClick={() => recomputeMatches.mutate()} disabled={recomputeMatches.isPending}>
          Recalcular
        </Button>
      </CardHeader>
      <CardContent className="pt-4 text-sm">
        {!matches.data || matches.data.length === 0 ? (
          <p className="text-slate-500">Sin afinidades calculadas aún para esta convocatoria.</p>
        ) : (
          <div className="grid gap-2 sm:grid-cols-2">
            {matches.data.map((m) => {
              const vocabulary = statusVocabulary[m.status] ?? statusVocabulary.suggested;
              const pending = decideMatch.isPending && decideMatch.variables?.matchId === m.id;
              return (
                <div
                  key={m.id}
                  className="flex items-start justify-between gap-2 rounded-lg border border-slate-200 p-2.5 text-xs dark:border-slate-800"
                >
                  <div>
                    <p className="font-semibold">{m.faculty_name}</p>
                    <p className="text-slate-500">{m.axis_label}</p>
                    <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                      <Badge tone={vocabulary.tone}>{vocabulary.label}</Badge>
                      {m.status === "suggested" && (
                        <>
                          <Button
                            size="sm"
                            variant="outline"
                            disabled={pending}
                            aria-label={`Confirmar la sugerencia de ${m.faculty_name}`}
                            onClick={() => decideMatch.mutate({ matchId: m.id, status: "confirmed" })}
                          >
                            <Check className="h-3.5 w-3.5" /> Confirmar
                          </Button>
                          <Button
                            size="sm"
                            variant="ghost"
                            disabled={pending}
                            aria-label={`Rechazar la sugerencia de ${m.faculty_name}`}
                            onClick={() => decideMatch.mutate({ matchId: m.id, status: "rejected" })}
                          >
                            <X className="h-3.5 w-3.5" /> Rechazar
                          </Button>
                        </>
                      )}
                    </div>
                  </div>
                  <Badge tone="high">{Math.round(m.final_score * 100)}%</Badge>
                </div>
              );
            })}
          </div>
        )}
      </CardContent>
    </Card>
  );
}
