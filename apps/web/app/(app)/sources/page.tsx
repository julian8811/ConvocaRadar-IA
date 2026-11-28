"use client";

import { AlertTriangle, Play, Plus, RefreshCw } from "lucide-react";
import Link from "next/link";
import { FormEvent, useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { ErrorState, LoadingState } from "@/components/ui/state";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { api, isAbortError, RUN_ALL_ABORT_MESSAGE, RUN_SOURCE_ABORT_MESSAGE } from "@/lib/api";
import { invalidateDashboardQueries } from "@/lib/dashboard-refresh";
import type { SelectorDiagnostic, SourceHealth } from "@/lib/types";

function translateSourceStatus(status: string) {
  const map: Record<string, string> = {
    healthy: "Sana",
    degraded: "Degradada",
    failing: "Fallando",
    idle: "Inactiva",
  };
  return map[status] ?? status;
}

function translateRunStatus(status: string) {
  const map: Record<string, string> = {
    success: "Éxito",
    failed: "Fallida",
    queued: "En cola",
    running: "En ejecución",
    scheduled: "Programada",
    pending: "Pendiente",
  };
  return map[status] ?? status;
}

function formatPercent(value: number) {
  return `${Math.round(value)}%`;
}

function formatNumber(value: number) {
  return new Intl.NumberFormat("es-CO", { maximumFractionDigits: 1 }).format(value);
}

function formatDuration(seconds: number | null) {
  if (seconds === null || Number.isNaN(seconds)) return "Sin dato";
  if (seconds < 60) return `${Math.round(seconds)} s`;
  const minutes = Math.floor(seconds / 60);
  const remaining = Math.round(seconds % 60);
  return `${minutes} min ${remaining.toString().padStart(2, "0")} s`;
}

function formatDays(value: number | null) {
  if (value === null || Number.isNaN(value)) return "Sin dato";
  return `${value} d`;
}

export default function SourcesPage() {
  const queryClient = useQueryClient();
  const [sourceType, setSourceType] = useState("html");
  const [runningSourceId, setRunningSourceId] = useState<string | null>(null);
  const [sweepTaskId, setSweepTaskId] = useState<string | null>(null);
  const [quarantineView, setQuarantineView] = useState<{ sourceName: string; items: Array<Record<string, unknown>> } | null>(null);
  const [diagView, setDiagView] = useState<{ sourceName: string; data: SelectorDiagnostic } | null>(null);
  const diagnoseMutation = useMutation({
    mutationFn: ({ id, apply }: { id: string; name: string; apply?: boolean }) =>
      api.diagnoseSourceSelectors(id, { apply: Boolean(apply) }),
    onSuccess: (data, vars) => {
      setDiagView({ sourceName: vars.name, data });
      if (data.applied) {
        toast.success("Selector CSS aplicado a la configuración de la fuente");
        queryClient.invalidateQueries({ queryKey: ["sources"] });
      }
    },
    onError: (err) => toast.error(err instanceof Error ? err.message : "No se pudo diagnosticar la fuente"),
  });
  const sources = useQuery({ queryKey: ["sources"], queryFn: api.sources });
  const quarantineMutation = useMutation({
    mutationFn: async (src: { id: string; name: string }) => {
      const rep = await api.sourceQuarantine(src.id);
      return { sourceName: src.name, items: rep.items };
    },
    onSuccess: (res) => setQuarantineView(res),
    onError: (err) => toast.error(err instanceof Error ? err.message : "Error cargando cuarentena"),
  });
  const sourceHealth = useQuery({ queryKey: ["source-health"], queryFn: api.sourceHealth });
  const tasks = useQuery({
    queryKey: ["tasks"],
    queryFn: api.tasks,
    refetchInterval: 3000,
  });
  const activeSweepTaskId = useMemo(() => {
    if (sweepTaskId || !tasks.data) return null;
    return tasks.data
      .filter((task) => task.task_type === "source_sweep" && ["queued", "running"].includes(task.status))
      .sort((a, b) => new Date(b.created_at).getTime() - new Date(a.created_at).getTime())[0]?.id ?? null;
  }, [sweepTaskId, tasks.data]);
  const trackedSweepTaskId = sweepTaskId ?? activeSweepTaskId;
  const sweepTask = useQuery({
    queryKey: ["task", trackedSweepTaskId],
    queryFn: () => api.task(trackedSweepTaskId!),
    enabled: Boolean(trackedSweepTaskId),
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      return status && ["success", "failed", "degraded", "skipped"].includes(status)
        ? false
        : 1500;
    },
  });
  const actionLinkClass =
    "inline-flex h-8 items-center justify-center gap-2 rounded-md border border-slate-300 bg-white px-3 text-xs font-medium text-slate-900 shadow-sm transition-colors hover:bg-slate-50 hover:text-slate-950 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100 dark:hover:bg-slate-800";

  const [filterName, setFilterName] = useState("");
  const [filterType, setFilterType] = useState("all");
  const [filterStatus, setFilterStatus] = useState("all");
  const [filterTier, setFilterTier] = useState("all");
  const healthByKey = useMemo(() => {
    const map = new Map<string, SourceHealth>();
    for (const h of sourceHealth.data ?? []) map.set(h.key, h);
    return map;
  }, [sourceHealth.data]);

  const healthItems = useMemo(() => sourceHealth.data ?? [], [sourceHealth.data]);

  const filteredSources = useMemo(() => {
    if (!sources.data) return [];
    return sources.data.filter((source) => {
      if (filterName && !source.name.toLowerCase().includes(filterName.toLowerCase()) && !source.key.toLowerCase().includes(filterName.toLowerCase())) return false;
      if (filterType !== "all" && source.source_type !== filterType) return false;
      if (filterStatus !== "all") {
        const healthItem = healthItems.find((h) => h.source_id === source.id);
        if (!healthItem || healthItem.status !== filterStatus) return false;
      }
      const healthItem = healthByKey.get(source.key);
      const tier = healthItem?.tier ?? null;
      if (filterTier !== "all" && tier !== filterTier) return false;
      return true;
    });
  }, [sources.data, healthItems, healthByKey, filterName, filterType, filterStatus, filterTier]);

  const healthSummary = useMemo(() => {
    if (!healthItems.length) {
      return { avgSuccess: 0, avgFailure: 0, avgItems: 0, avgDuration: 0, stale: 0 };
    }
    const avgSuccess = healthItems.reduce((sum, item) => sum + item.success_rate, 0) / healthItems.length;
    const avgFailure = healthItems.reduce((sum, item) => sum + item.failure_rate, 0) / healthItems.length;
    const avgItems = healthItems.reduce((sum, item) => sum + item.average_items_found, 0) / healthItems.length;
    const durationItems = healthItems.filter((item) => item.last_run_duration_seconds !== null);
    const avgDuration = durationItems.length
      ? durationItems.reduce((sum, item) => sum + (item.last_run_duration_seconds ?? 0), 0) / durationItems.length
      : 0;
    const stale = healthItems.filter((item) => (item.days_since_last_success ?? Number.POSITIVE_INFINITY) >= 7).length;
    return { avgSuccess, avgFailure, avgItems, avgDuration, stale };
  }, [healthItems]);

  const createSource = useMutation({
    mutationFn: api.createSource,
    onSuccess: () => {
      toast.success("Fuente creada");
      queryClient.invalidateQueries({ queryKey: ["sources"] });
      queryClient.invalidateQueries({ queryKey: ["source-health"] });
      queryClient.invalidateQueries({ queryKey: ["opportunities"] });
      queryClient.invalidateQueries({ queryKey: ["admin-metrics"] });
      queryClient.invalidateQueries({ queryKey: ["source-runs-overview"] });
      void invalidateDashboardQueries(queryClient);
    },
    onError: (error) => toast.error(error instanceof Error ? error.message : "No se pudo crear la fuente"),
  });

  const runSource = useMutation({
    mutationFn: api.runSource,
    onSuccess: (run) => {
      const status = typeof run === "object" && run && "status" in run ? String(run.status) : "success";
      toast.success(status === "queued" ? "Ejecución encolada" : "Ejecución completada");
      queryClient.invalidateQueries({ queryKey: ["sources"] });
      queryClient.invalidateQueries({ queryKey: ["source-health"] });
      queryClient.invalidateQueries({ queryKey: ["tasks"] });
      queryClient.invalidateQueries({ queryKey: ["opportunities"] });
      queryClient.invalidateQueries({ queryKey: ["admin-metrics"] });
      queryClient.invalidateQueries({ queryKey: ["source-runs-overview"] });
      void invalidateDashboardQueries(queryClient);
    },
    onError: (error) => {
      // A client-side abort does NOT mean the run failed — the scrape may
      // still be working server-side. Show a friendly message instead of
      // the raw DOM "AbortError: signal is aborted without reason".
      if (isAbortError(error)) {
        toast.info(RUN_SOURCE_ABORT_MESSAGE);
        return;
      }
      toast.error(error instanceof Error ? error.message : "No se pudo ejecutar la fuente");
    },
    onSettled: () => setRunningSourceId(null),
  });

  const runAllSources = useMutation({
    mutationFn: api.runAllSources,
    onSuccess: (response) => {
      setSweepTaskId(response.task_id);
      // T2: the endpoint answers 202 before loading the catalog, so the
      // counts are not known yet — point at the progress card instead.
      toast.success("Barrido iniciado en segundo plano; sigue el progreso aquí");
      queryClient.invalidateQueries({ queryKey: ["sources"] });
      queryClient.invalidateQueries({ queryKey: ["source-health"] });
      queryClient.invalidateQueries({ queryKey: ["tasks"] });
      queryClient.invalidateQueries({ queryKey: ["opportunities"] });
      queryClient.invalidateQueries({ queryKey: ["admin-metrics"] });
      queryClient.invalidateQueries({ queryKey: ["source-runs-overview"] });
      void invalidateDashboardQueries(queryClient);
    },
    onError: (error) => {
      // T1: a client-side abort does NOT mean the sweep failed — the server
      // keeps running it. Show a friendly message instead of the raw DOM
      // "AbortError: signal is aborted without reason".
      if (isAbortError(error)) {
        toast.info(RUN_ALL_ABORT_MESSAGE);
        queryClient.invalidateQueries({ queryKey: ["tasks"] });
        return;
      }
      toast.error(error instanceof Error ? error.message : "No se pudo lanzar la corrida masiva");
    },
  });

  useEffect(() => {
    const status = sweepTask.data?.status;
    if (!status || !["success", "failed", "degraded", "skipped"].includes(status)) return;
    void queryClient.invalidateQueries({ queryKey: ["sources"] });
    void queryClient.invalidateQueries({ queryKey: ["source-health"] });
    void queryClient.invalidateQueries({ queryKey: ["tasks"] });
    void queryClient.invalidateQueries({ queryKey: ["opportunities"] });
    void invalidateDashboardQueries(queryClient);
  }, [queryClient, sweepTask.data?.status]);

  const sweepResult = sweepTask.data?.result ?? {};
  const sweepCompleted = Number(sweepResult.completed ?? 0);
  const sweepTotal = Number(sweepResult.total ?? 0);
  const sweepFailed = Number(sweepResult.failed ?? 0);
  const sweepPercent = sweepTotal > 0 ? Math.min(Math.round((sweepCompleted / sweepTotal) * 100), 100) : 0;

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const baseUrl = String(form.get("base_url"));
    let hostname = "";
    try {
      hostname = new URL(baseUrl).hostname;
    } catch {
      hostname = "";
    }

    createSource.mutate({
      name: form.get("name"),
      key: form.get("key"),
      base_url: baseUrl,
      country: form.get("country") || "Colombia",
      region: form.get("region") || "LatAm",
      source_type: sourceType,
      category: String(form.get("category") || "innovacion")
        .split(",")
        .map((item) => item.trim())
        .filter(Boolean),
      allowed_domains: hostname ? [hostname] : [],
    });
    event.currentTarget.reset();
  }

  return (
    <section className="space-y-6">
      <div className="flex flex-col gap-3 lg:flex-row lg:items-end lg:justify-between">
        <div>
          <h1 className="text-3xl font-semibold tracking-tight text-slate-950 dark:text-white">Fuentes</h1>
          <p className="mt-2 max-w-2xl text-sm text-slate-600 dark:text-slate-400">
            Configura fuentes HTML, API, PDF, RSS, manuales o híbridas.
          </p>
        </div>
        <Button variant="outline" onClick={() => runAllSources.mutate()} disabled={runAllSources.isPending || sweepTask.data?.status === "running"}>
          <RefreshCw className={`h-4 w-4 ${runAllSources.isPending || sweepTask.data?.status === "running" ? "animate-spin" : ""}`} />
          {runAllSources.isPending || sweepTask.data?.status === "running" ? "Ejecutando fuentes..." : "Ejecutar todas"}
        </Button>
      </div>

      {runAllSources.isPending || sweepTaskId ? (
        <Card className="overflow-hidden border-[#00b3af]/30">
          <CardContent className="p-5">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <p className="text-sm font-semibold text-slate-950 dark:text-white">Progreso de ejecución</p>
                <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
                  {runAllSources.isPending
                    ? "Preparando el lote de fuentes..."
                    : `${sweepCompleted} de ${sweepTotal} fuentes procesadas${sweepFailed ? ` · ${sweepFailed} con error` : ""}`}
                </p>
              </div>
              <Badge tone={sweepTask.data?.status ?? "running"}>{translateRunStatus(sweepTask.data?.status ?? "running")}</Badge>
            </div>
            <div className="mt-4 h-2.5 overflow-hidden rounded-full bg-slate-100 dark:bg-slate-800" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={sweepPercent}>
              <div className="h-full rounded-full bg-gradient-to-r from-[#005652] to-[#00b3af] transition-[width] duration-500" style={{ width: `${runAllSources.isPending ? 4 : sweepPercent}%` }} />
            </div>
          </CardContent>
        </Card>
      ) : null}

      <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-6">
        <MetricCard title="Fuentes activas" value={String(sources.data?.filter((source) => source.enabled).length ?? 0)} detail="Conectadas y listas para ejecutar" />
        <MetricCard title="Éxito promedio" value={formatPercent(healthSummary.avgSuccess)} detail="Éxito reciente por fuente" />
        <MetricCard title="Fallo promedio" value={formatPercent(healthSummary.avgFailure)} detail="Corridas fallidas recientes" />
        <MetricCard title="Ítems promedio" value={formatNumber(healthSummary.avgItems)} detail="Resultados por corrida" />
        <MetricCard title="Fuentes obsoletas" value={String(healthSummary.stale)} detail="Sin éxito reciente suficiente" />
        <MetricCard title="Duración media" value={formatDuration(healthSummary.avgDuration)} detail="Tiempo promedio de scraping" />
      </div>

      <Card>
        <CardHeader className="border-b border-slate-200 dark:border-slate-700 pb-4">
          <CardTitle className="text-slate-950 dark:text-white">Nueva fuente</CardTitle>
          <CardDescription>Alta rápida con tipo html, api, rss, hybrid, pdf o manual.</CardDescription>
        </CardHeader>
        <CardContent className="pt-5">
          <form className="grid gap-3 md:grid-cols-4" onSubmit={submit}>
            <Input name="name" placeholder="Nombre" required />
            <Input name="key" placeholder="Clave única" required />
            <Input name="base_url" placeholder="https://..." required />
            <Input name="country" placeholder="País" defaultValue="Colombia" />
            <Input name="region" placeholder="Región" defaultValue="LatAm" />
            <Input name="category" placeholder="Categorías (coma)" defaultValue="innovacion" />
            <label className="flex flex-col gap-1 text-sm text-slate-700 dark:text-slate-300">
              Tipo de fuente
              <Select
                name="source_type"
                value={sourceType}
                onChange={(event) => setSourceType(event.target.value)}
              >
                <option value="html">html</option>
                <option value="api">api</option>
                <option value="rss">rss</option>
                <option value="hybrid">hybrid</option>
                <option value="pdf">pdf</option>
                <option value="manual">manual</option>
              </Select>
            </label>
            <Button className="md:col-span-4" disabled={createSource.isPending}>
              <Plus className="h-4 w-4" />
              Crear fuente
            </Button>
          </form>
        </CardContent>
      </Card>

      {sources.isLoading || sourceHealth.isLoading ? <LoadingState label="Cargando fuentes" /> : null}
      {sources.error ? <ErrorState message={sources.error.message} /> : null}
      {sourceHealth.error ? <ErrorState message={sourceHealth.error.message} /> : null}

      {sources.data ? (
        <Card>
          <CardHeader className="border-b border-slate-200 dark:border-slate-700 pb-4">
            <CardTitle className="text-slate-950 dark:text-white">
              Fuentes registradas
              <span className="ml-2 text-sm font-normal text-slate-500">({filteredSources.length} de {sources.data.length})</span>
            </CardTitle>
            <CardDescription>Estado operativo y última ejecución de cada fuente.</CardDescription>
          </CardHeader>
          <div className="flex flex-wrap items-center gap-3 border-b border-slate-200 px-4 py-3 dark:border-slate-700">
            <input
              className="h-9 w-full max-w-xs rounded-md border border-slate-300 bg-white px-3 text-sm text-slate-950 outline-none transition-colors placeholder:text-slate-400 focus:border-sky-400 focus:ring-2 focus:ring-sky-400/20 dark:border-slate-600 dark:bg-slate-900 dark:text-slate-100 dark:placeholder:text-slate-500"
              placeholder="Buscar por nombre o clave..."
              value={filterName}
              onChange={(e) => setFilterName(e.target.value)}
            />
            <select
              className="h-9 rounded-md border border-slate-300 bg-white px-3 text-sm text-slate-950 outline-none dark:border-slate-600 dark:bg-slate-900 dark:text-slate-100"
              value={filterType}
              onChange={(e) => setFilterType(e.target.value)}
            >
              <option value="all">Todos los tipos</option>
              <option value="html">html</option>
              <option value="api">api</option>
              <option value="rss">rss</option>
              <option value="hybrid">hybrid</option>
              <option value="pdf">pdf</option>
              <option value="manual">manual</option>
            </select>
            <select
              className="h-9 rounded-md border border-slate-300 bg-white px-3 text-sm text-slate-950 outline-none dark:border-slate-600 dark:bg-slate-900 dark:text-slate-100"
              value={filterStatus}
              onChange={(e) => setFilterStatus(e.target.value)}
            >
              <option value="all">Todos los estados</option>
              <option value="healthy">Sanas</option>
              <option value="degraded">Degradadas</option>
              <option value="failing">Fallando</option>
            </select>
            <select
              className="h-9 rounded-md border border-slate-300 bg-white px-3 text-sm text-slate-950 outline-none dark:border-slate-600 dark:bg-slate-900 dark:text-slate-100"
              value={filterTier}
              onChange={(e) => setFilterTier(e.target.value)}
            >
              <option value="all">Todos los niveles</option>
              <option value="strategic">Estratégica</option>
              <option value="complementary">Complementaria</option>
              <option value="experimental">Experimental</option>
            </select>
          </div>
          <CardContent className="overflow-x-auto p-0">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Nombre</TableHead>
                  <TableHead>Tipo</TableHead>
                  <TableHead>Nivel</TableHead>
                  <TableHead>País</TableHead>
                  <TableHead>Estado</TableHead>
                  <TableHead>Última ejecución</TableHead>
                  <TableHead>Acciones</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {filteredSources.map((source) => (
                  <TableRow key={source.id}>
                    <TableCell className="font-medium text-slate-950 dark:text-white">{source.name}</TableCell>
                    <TableCell>{source.source_type}</TableCell>
                    <TableCell>
                      {(() => {
                        const healthItem = healthByKey.get(source.key);
                        const tier = healthItem?.tier;
                        if (!tier) return <span className="text-xs text-slate-400">—</span>;
                        const colors: Record<string, string> = {
                          strategic: "bg-emerald-100 text-emerald-800 dark:bg-emerald-900/30 dark:text-emerald-300",
                          complementary: "bg-sky-100 text-sky-800 dark:bg-sky-900/30 dark:text-sky-300",
                          experimental: "bg-amber-100 text-amber-800 dark:bg-amber-900/30 dark:text-amber-300",
                        };
                        const labels: Record<string, string> = {
                          strategic: "Estratégica",
                          complementary: "Complementaria",
                          experimental: "Experimental",
                        };
                        return (
                          <span className={`inline-block rounded-full px-2 py-0.5 text-xs font-medium ${colors[tier] ?? "bg-slate-100 text-slate-600"}`}>
                            {labels[tier] ?? tier}
                          </span>
                        );
                      })()}
                    </TableCell>
                    <TableCell>{source.country}</TableCell>
                    <TableCell>
                      <Badge tone={source.enabled ? "open" : "closed"}>{source.enabled ? "activa" : "inactiva"}</Badge>
                    </TableCell>
                    <TableCell>{source.last_run_at ? new Date(source.last_run_at).toLocaleString("es-CO") : "Sin ejecución"}</TableCell>
                    <TableCell>
                      <Button
                        variant="outline"
                        size="sm"
                        onClick={() => { setRunningSourceId(source.id); runSource.mutate(source.id); }}
                        disabled={runSource.isPending || runAllSources.isPending || sweepTask.data?.status === "running"}
                      >
                        {runningSourceId === source.id ? <RefreshCw className="h-4 w-4 animate-spin" /> : <Play className="h-4 w-4" />}
                        {runningSourceId === source.id ? "Ejecutando..." : "Ejecutar"}
                      </Button>
                      <Link href={`/sources/${source.id}/runs`} className={`ml-2 ${actionLinkClass}`}>
                        Ejecuciones
                      </Link>
                      <Button
                        variant="ghost"
                        size="sm"
                        className="ml-1"
                        onClick={() => quarantineMutation.mutate({ id: source.id, name: source.name })}
                      >
                        Cuarentena
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        className="ml-1"
                        onClick={() => diagnoseMutation.mutate({ id: source.id, name: source.name })}
                        disabled={diagnoseMutation.isPending}
                      >
                        Diagnosticar
                      </Button>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </CardContent>
        </Card>
      ) : null}

      {sourceHealth.data ? (
        <Card>
          <CardHeader className="border-b border-slate-200 dark:border-slate-700 pb-4">
            <CardTitle className="flex items-center gap-2 text-slate-950 dark:text-white">
              <AlertTriangle className="h-4 w-4" />
              Salud detallada de fuentes
            </CardTitle>
            <CardDescription>Éxito, fallos, volumen promedio y tiempo desde el último éxito por fuente.</CardDescription>
          </CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Fuente</TableHead>
                  <TableHead>Estado</TableHead>
                  <TableHead>Éxito</TableHead>
                  <TableHead>Fallos</TableHead>
                  <TableHead>Ítems</TableHead>
                  <TableHead>Último éxito</TableHead>
                  <TableHead>Duración</TableHead>
                  <TableHead>Último estado</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {healthItems.map((item: SourceHealth) => (
                  <TableRow key={item.source_id}>
                    <TableCell>
                      <div>
                        <p className="font-medium text-slate-950 dark:text-white">{item.name}</p>
                        <p className="text-xs text-slate-500 dark:text-slate-400">{item.key}</p>
                      </div>
                    </TableCell>
                    <TableCell>
                      <Badge tone={item.status}>{translateSourceStatus(item.status)}</Badge>
                    </TableCell>
                    <TableCell>{formatPercent(item.success_rate)}</TableCell>
                    <TableCell>{formatPercent(item.failure_rate)}</TableCell>
                    <TableCell>
                      <div className="flex flex-col">
                        <span>Detectados: {formatNumber(item.recent_items_found)}</span>
                        <span className="text-xs text-slate-500 dark:text-slate-400">Promedio: {formatNumber(item.average_items_found)}</span>
                      </div>
                    </TableCell>
                    <TableCell>{formatDays(item.days_since_last_success)}</TableCell>
                    <TableCell>{formatDuration(item.last_run_duration_seconds)}</TableCell>
                    <TableCell>{translateRunStatus(item.last_run_status ?? "idle")}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </CardContent>
        </Card>
      ) : null}

      {(sourceHealth.data ?? []).some((item) => item.status === "degraded" || item.status === "failing") ? (
        <Card>
          <CardHeader className="border-b border-slate-200 dark:border-slate-700 pb-4">
            <CardTitle className="text-slate-950 dark:text-white">Fuentes que requieren atención</CardTitle>
            <CardDescription>Solo fuentes degradadas o en falla — mismo criterio que el panel (sin inactivas).</CardDescription>
          </CardHeader>
          <CardContent className="grid gap-3 pt-5 md:grid-cols-2">
            {healthItems
              .filter((item) => item.status === "degraded" || item.status === "failing")
              .map((item) => (
                <div key={item.source_id} className="rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 p-4">
                  <div className="flex items-start justify-between gap-3">
                    <div>
                      <p className="text-sm font-medium text-slate-950 dark:text-white">{item.name}</p>
                      <p className="text-xs text-slate-500 dark:text-slate-400">{item.key}</p>
                    </div>
                    <Badge tone={item.status}>{translateSourceStatus(item.status)}</Badge>
                  </div>
                  <div className="mt-3 grid gap-2 text-sm text-slate-700 dark:text-slate-300">
                    <p>Éxito: {formatPercent(item.success_rate)}</p>
                    <p>Fallos: {formatPercent(item.failure_rate)}</p>
                    <p>Último éxito: {formatDays(item.days_since_last_success)}</p>
                    <p>Duración: {formatDuration(item.last_run_duration_seconds)}</p>
                    <p className="truncate text-xs text-slate-500 dark:text-slate-400">{item.last_error ?? "Sin error reciente"}</p>
                  </div>
                </div>
              ))}
          </CardContent>
        </Card>
      ) : null}

      {quarantineView && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4">
          <Card className="max-h-[80vh] w-full max-w-2xl overflow-y-auto">
            <CardHeader className="flex flex-row items-center justify-between border-b border-slate-200 dark:border-slate-700">
              <CardTitle>Cuarentena · {quarantineView.sourceName}</CardTitle>
              <Button variant="outline" size="sm" onClick={() => setQuarantineView(null)}>
                Cerrar
              </Button>
            </CardHeader>
            <CardContent className="pt-4 space-y-2 text-xs">
              {quarantineView.items.length === 0 ? (
                <p className="text-slate-500">Sin ítems rechazados o en cuarentena para esta fuente.</p>
              ) : (
                quarantineView.items.map((it, i) => (
                  <pre key={i} className="overflow-x-auto rounded bg-slate-100 p-2 dark:bg-slate-900">
                    {JSON.stringify(it, null, 2)}
                  </pre>
                ))
              )}
            </CardContent>
          </Card>
        </div>
      )}

      {diagView && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4">
          <Card className="max-h-[85vh] w-full max-w-3xl overflow-y-auto">
            <CardHeader className="flex flex-row items-center justify-between border-b border-slate-200 dark:border-slate-700">
              <div>
                <CardTitle>Diagnóstico de Selectores · {diagView.sourceName}</CardTitle>
                <CardDescription>{diagView.data.tested_url}</CardDescription>
              </div>
              <Button variant="outline" size="sm" onClick={() => setDiagView(null)}>
                Cerrar
              </Button>
            </CardHeader>
            <CardContent className="space-y-4 pt-4 text-sm">
              <div className="flex flex-wrap items-center gap-2">
                <Badge tone={diagView.data.reachable ? "healthy" : "failing"}>
                  HTTP {diagView.data.http_status ?? "N/A"}
                </Badge>
                {diagView.data.waf_suspected ? <Badge tone="closing_soon">Posible WAF / Captcha</Badge> : null}
                {diagView.data.applied ? <Badge tone="open">Aplicado</Badge> : null}
              </div>
              <p className="text-sm text-slate-700 dark:text-slate-300">{diagView.data.diagnosis}</p>
              {diagView.data.candidates.length > 0 ? (
                <div className="space-y-2">
                  <div className="flex items-center justify-between">
                    <p className="text-xs font-semibold uppercase text-slate-500">Selectores candidatos</p>
                    <Button
                      size="sm"
                      disabled={diagnoseMutation.isPending}
                      onClick={() =>
                        diagnoseMutation.mutate({
                          id: diagView.data.source_id,
                          name: diagView.sourceName,
                          apply: true,
                        })
                      }
                    >
                      Aplicar mejor selector
                    </Button>
                  </div>
                  {diagView.data.candidates.map((cand) => (
                    <div key={cand.selector} className="rounded border border-slate-200 p-3 text-xs dark:border-slate-700">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <code className="font-mono font-semibold text-[#005652] dark:text-[#8ce5e2]">{cand.selector}</code>
                        <span>
                          Confianza {Math.round(cand.confidence * 100)}% · {cand.match_count} nodos · {cand.link_count} enlaces
                        </span>
                      </div>
                      {cand.sample_titles.length > 0 && (
                        <p className="mt-1 text-slate-500">Muestras: {cand.sample_titles.join(" | ")}</p>
                      )}
                    </div>
                  ))}
                </div>
              ) : null}
            </CardContent>
          </Card>
        </div>
      )}
    </section>
  );
}

function MetricCard({ title, value, detail }: { title: string; value: string; detail: string }) {
  return (
    <Card>
      <CardContent className="p-4">
        <p className="text-xs uppercase tracking-[0.18em] text-slate-500 dark:text-slate-400">{title}</p>
        <p className="mt-1 text-2xl font-semibold text-slate-950 dark:text-white">{value}</p>
        <p className="text-xs text-slate-500 dark:text-slate-400">{detail}</p>
      </CardContent>
    </Card>
  );
}
