"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Award, CheckCircle2, Coins, Layers, RefreshCw, TrendingUp } from "lucide-react";
import Link from "next/link";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ErrorState } from "@/components/ui/state";
import { api } from "@/lib/api";
import { invalidateDashboardQueries } from "@/lib/dashboard-refresh";

function formatMoney(amount: number) {
  if (!amount) return "$0";
  return new Intl.NumberFormat("es-CO", {
    style: "currency",
    currency: "COP",
    maximumFractionDigits: 0,
  }).format(amount);
}

export function RoiZone() {
  const queryClient = useQueryClient();
  const roi = useQuery({
    queryKey: ["dashboard-roi"],
    queryFn: api.dashboardRoi,
    refetchInterval: 30_000,
    refetchOnMount: "always",
    refetchOnWindowFocus: true,
    refetchOnReconnect: true,
    staleTime: 0,
  });

  const runBatchMatches = useMutation({
    mutationFn: () => api.runFacultyMatchesBatch(100),
    onSuccess: async (res) => {
      toast.success(`Matching ejecutado: ${res.processed} procesadas, ${res.matches} afinidades.`);
      await Promise.all([
        invalidateDashboardQueries(queryClient),
        queryClient.invalidateQueries({ queryKey: ["faculty-matrix"] }),
      ]);
    },
    onError: (err) => toast.error(err instanceof Error ? err.message : "No se pudo ejecutar matching"),
  });

  if (roi.isLoading) {
    return (
      <Card className="border-[#005652]/15 bg-white dark:border-slate-800 dark:bg-slate-900/70">
        <CardContent className="flex items-center gap-2 p-6 text-sm text-slate-500">
          <RefreshCw className="h-4 w-4 animate-spin" />
          Cargando analítica institucional y afinidad por facultad...
        </CardContent>
      </Card>
    );
  }
  if (roi.error) {
    return (
      <div className="space-y-2">
        <ErrorState message={roi.error instanceof Error ? roi.error.message : "No se pudo cargar ROI institucional"} />
        <Button variant="outline" size="sm" onClick={() => void roi.refetch()}>
          Reintentar
        </Button>
      </div>
    );
  }
  if (!roi.data) {
    return null;
  }
  const d = roi.data;

  return (
    <Card className="border-[#005652]/15 bg-white dark:border-slate-800 dark:bg-slate-900/70">
      <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <p className="text-xs font-semibold uppercase tracking-[0.18em] text-[#005652] dark:text-[#8ce5e2]">
            Impacto institucional y embudo
          </p>
          <CardTitle className="mt-1 text-lg">ROI y seguimiento de postulaciones</CardTitle>
        </div>
        <div className="flex flex-wrap gap-2">
          <Link href="/pipeline">
            <Button variant="outline" size="sm">
              Ver tablero Kanban
            </Button>
          </Link>
          <Button size="sm" onClick={() => runBatchMatches.mutate()} disabled={runBatchMatches.isPending}>
            Recalcular afinidad facultades
          </Button>
        </div>
      </CardHeader>
      <CardContent className="space-y-5">
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <div className="rounded-xl border border-slate-200 bg-slate-50/80 p-3 dark:border-slate-800 dark:bg-slate-950/40">
            <div className="flex items-center gap-2 text-xs text-slate-500">
              <Layers className="h-4 w-4 text-[#005652]" /> En seguimiento
            </div>
            <p className="mt-1 text-2xl font-bold">{d.tracked_count}</p>
            <p className="text-xs text-slate-500">de {d.total_active} activas</p>
          </div>
          <div className="rounded-xl border border-slate-200 bg-slate-50/80 p-3 dark:border-slate-800 dark:bg-slate-950/40">
            <div className="flex items-center gap-2 text-xs text-slate-500">
              <TrendingUp className="h-4 w-4 text-emerald-600" /> Tasa de éxito
            </div>
            <p className="mt-1 text-2xl font-bold">{d.conversion_rate}%</p>
            <p className="text-xs text-slate-500">{d.won_count} adjudicadas / {d.submitted_count} postuladas</p>
          </div>
          <div className="rounded-xl border border-slate-200 bg-slate-50/80 p-3 dark:border-slate-800 dark:bg-slate-950/40">
            <div className="flex items-center gap-2 text-xs text-slate-500">
              <Coins className="h-4 w-4 text-amber-600" /> Potencial en pipeline
            </div>
            <p className="mt-1 text-lg font-bold">{formatMoney(d.pipeline_potential_amount)}</p>
            <p className="text-xs text-slate-500">Monto acumulado en curso</p>
          </div>
          <div className="rounded-xl border border-slate-200 bg-slate-50/80 p-3 dark:border-slate-800 dark:bg-slate-950/40">
            <div className="flex items-center gap-2 text-xs text-slate-500">
              <Award className="h-4 w-4 text-cyan-600" /> Recursos adjudicados
            </div>
            <p className="mt-1 text-lg font-bold">{formatMoney(d.awarded_total_amount)}</p>
            <p className="text-xs text-slate-500">
              Cola pendiente: {d.pending_backlog_count} · Resúmenes cortos: {d.short_summary_count}
            </p>
          </div>
        </div>

        <div className="grid gap-4 lg:grid-cols-2">
          <div className="rounded-xl border border-slate-200 p-4 dark:border-slate-800">
            <p className="mb-3 text-xs font-semibold uppercase tracking-wider text-slate-500">
              Embudo por etapa
            </p>
            <div className="flex flex-wrap gap-2">
              {d.stage_funnel.map((st) => (
                <Badge key={st.stage} tone="medium" className="gap-1.5 px-2.5 py-1">
                  <span>{st.label}:</span>
                  <span className="font-bold">{st.count}</span>
                </Badge>
              ))}
            </div>
          </div>
          <div className="rounded-xl border border-slate-200 p-4 dark:border-slate-800">
            <p className="mb-3 text-xs font-semibold uppercase tracking-wider text-slate-500">
              Afinidad por facultad
            </p>
            <div className="grid gap-2 sm:grid-cols-2">
              {d.by_faculty.map((f) => (
                <div key={f.faculty_id} className="flex items-center justify-between rounded-lg bg-slate-50 px-3 py-2 text-xs dark:bg-slate-950/50">
                  <span className="truncate font-medium">{f.faculty_name}</span>
                  <span className="shrink-0 font-semibold text-[#005652] dark:text-[#8ce5e2]">
                    {f.matches_count} afines · {f.pipeline_count} lideradas
                  </span>
                </div>
              ))}
              {d.by_faculty.length === 0 && (
                <p className="text-xs text-slate-500">Sin facultades configuradas.</p>
              )}
            </div>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
          <CheckCircle2 className="h-3.5 w-3.5 text-[#005652]" />
          <span>Avales:</span>
          <span>Pendientes ({d.endorsement_counts.pending ?? 0})</span>
          <span>· En revisión ({d.endorsement_counts.in_review ?? 0})</span>
          <span>· Aprobados ({d.endorsement_counts.approved ?? 0})</span>
        </div>
      </CardContent>
    </Card>
  );
}
