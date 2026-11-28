"use client";

import { AlertTriangle, Activity, Copy, Database, KeyRound, Mail, RefreshCcw, ShieldCheck, Sparkles, Trash2, UserPlus, WandSparkles } from "lucide-react";
import { useState, type ElementType, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { ErrorState, LoadingState } from "@/components/ui/state";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { api } from "@/lib/api";
import { invalidateDashboardQueries } from "@/lib/dashboard-refresh";

export default function AdminPage() {
  const queryClient = useQueryClient();
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const sources = useQuery({ queryKey: ["sources"], queryFn: api.sources });
  const sourceHealth = useQuery({ queryKey: ["source-health"], queryFn: api.sourceHealth });
  const sourceRunsOverview = useQuery({ queryKey: ["source-runs-overview"], queryFn: api.sourceRunsOverview });
  const auditLogs = useQuery({ queryKey: ["audit-logs"], queryFn: api.auditLogs });
  const tasks = useQuery({ queryKey: ["tasks"], queryFn: api.tasks });
  const metrics = useQuery({ queryKey: ["admin-metrics"], queryFn: api.adminMetrics });
  const members = useQuery({ queryKey: ["org-members"], queryFn: api.orgMembers });

  const dedup = useMutation({
    mutationFn: api.deduplicateOpportunities,
    onSuccess: (r) => toast.success(`Deduplicación completada: ${JSON.stringify(r)}`),
  });
  const runMatches = useMutation({
    mutationFn: () => api.runFacultyMatchesBatch(100),
    onSuccess: (r) => toast.success(`Matching: ${r.processed} procesadas, ${r.matches} afinidades`),
  });
  const enrichEs = useMutation({
    mutationFn: () => api.enrichSpanishSummaries(100),
    onSuccess: (r) => toast.success(`Resúmenes normalizados: ${r.updated} de ${r.inspected}`),
  });
  const updateRole = useMutation({
    mutationFn: ({ id, role }: { id: string; role: string }) => api.updateMemberRole(id, role),
    onSuccess: () => {
      toast.success("Rol actualizado");
      queryClient.invalidateQueries({ queryKey: ["org-members"] });
    },
    onError: (err) => toast.error(err instanceof Error ? err.message : "No se pudo cambiar el rol"),
  });

  const [invEmail, setInvEmail] = useState("");
  const [invName, setInvName] = useState("");
  const [invRole, setInvRole] = useState("researcher");
  const [inviteOutput, setInviteOutput] = useState<{ email: string; tempPassword: string | null; resetUrl: string } | null>(null);

  const inviteMember = useMutation({
    mutationFn: (e: FormEvent) => {
      e.preventDefault();
      return api.inviteOrgMember({
        email: invEmail.trim(),
        name: invName.trim(),
        role: invRole,
      });
    },
    onSuccess: (res) => {
      toast.success(`Usuario creado: ${res.member.email}`);
      setInviteOutput({
        email: res.member.email,
        tempPassword: res.temp_password,
        resetUrl: res.reset_url,
      });
      setInvEmail("");
      setInvName("");
      queryClient.invalidateQueries({ queryKey: ["org-members"] });
    },
    onError: (err) => toast.error(err instanceof Error ? err.message : "No se pudo crear el usuario"),
  });

  const generateReset = useMutation({
    mutationFn: (memberId: string) => api.generateMemberResetLink(memberId),
    onSuccess: (res) => {
      setInviteOutput({ email: "Recuperación de clave", tempPassword: null, resetUrl: res.reset_url });
      if (typeof navigator !== "undefined" && navigator.clipboard) {
        void navigator.clipboard.writeText(res.reset_url).catch(() => {});
      }
      toast.success("Enlace de recuperación copiado");
    },
    onError: (err) => toast.error(err instanceof Error ? err.message : "No se pudo generar el enlace"),
  });

  const removeMember = useMutation({
    mutationFn: (memberId: string) => api.deleteOrgMember(memberId),
    onSuccess: () => {
      toast.success("Usuario eliminado");
      queryClient.invalidateQueries({ queryKey: ["org-members"] });
    },
    onError: (err) => toast.error(err instanceof Error ? err.message : "No se pudo eliminar el usuario"),
  });

  const retrySources = useMutation({
    mutationFn: api.retryDegradedSources,
    onSuccess: async (payload) => {
      toast.success(`Reintentos programados: ${payload.scheduled}`);
      await queryClient.invalidateQueries({ queryKey: ["source-health"] });
      await queryClient.invalidateQueries({ queryKey: ["tasks"] });
      await queryClient.invalidateQueries({ queryKey: ["admin-metrics"] });
    },
    onError: (error) => toast.error(error instanceof Error ? error.message : "No se pudieron programar reintentos"),
  });

  const bootstrapData = useMutation({
    mutationFn: api.bootstrapData,
    onSuccess: async (payload) => {
      toast.success(`Bootstrap completado (${String(payload.status ?? "ok")})`);
      await queryClient.invalidateQueries();
    },
    onError: (error) => toast.error(error instanceof Error ? error.message : "No se pudo ejecutar el bootstrap"),
  });

  const summarizeAll = useMutation({
    mutationFn: () => api.summarizeAllOpportunities(10),
    onSuccess: async (payload) => {
      toast.success(`Resúmenes generados: ${payload.summarized}/${payload.processed}`);
      await queryClient.invalidateQueries({ queryKey: ["opportunities"] });
    },
    onError: (error) => toast.error(error instanceof Error ? error.message : "No se pudieron generar resúmenes"),
  });

  const scoreAll = useMutation({
    mutationFn: () => api.scoreAllOpportunities(10),
    onSuccess: async (payload) => {
      toast.success(`Compatibilidades calculadas: ${payload.scored}/${payload.processed}`);
      await queryClient.invalidateQueries({ queryKey: ["admin-metrics"] });
      await invalidateDashboardQueries(queryClient);
    },
    onError: (error) => toast.error(error instanceof Error ? error.message : "No se pudieron calcular compatibilidades"),
  });

  const sendDigest = useMutation({
    mutationFn: api.sendWeeklyDigest,
    onSuccess: (payload) => {
      toast.success(
        payload.delivered
          ? `Resumen enviado (${payload.opportunities} oportunidades)`
          : `Resumen registrado (${payload.opportunities} oportunidades, SMTP en dry-run)`,
      );
    },
    onError: (error) => toast.error(error instanceof Error ? error.message : "No se pudo enviar el resumen"),
  });

  if (
    me.isLoading ||
    sources.isLoading ||
    sourceHealth.isLoading ||
    sourceRunsOverview.isLoading ||
    auditLogs.isLoading ||
    tasks.isLoading ||
    metrics.isLoading
  ) {
    return <LoadingState label="Cargando panel admin" />;
  }

  if (me.error) return <ErrorState message={me.error.message} />;
  if (auditLogs.error) return <ErrorState message={auditLogs.error.message} />;
  if (metrics.error) return <ErrorState message={metrics.error.message} />;
  if (sourceRunsOverview.error) return <ErrorState message={sourceRunsOverview.error.message} />;
  if (sourceHealth.error) return <ErrorState message={sourceHealth.error.message} />;

  const healthItems = sourceHealth.data ?? [];
  const runs = sourceRunsOverview.data ?? [];

  const healthCounts = {
    healthy: healthItems.filter((item) => item.status === "healthy").length,
    degraded: healthItems.filter((item) => item.status === "degraded").length,
    failing: healthItems.filter((item) => item.status === "failing").length,
    idle: healthItems.filter((item) => item.status === "idle").length,
  };

  const runCounts = {
    success: runs.filter((item) => item.status === "success").length,
    failed: runs.filter((item) => item.status === "failed").length,
    queued: runs.filter((item) => item.status === "queued").length,
    scheduled: runs.filter((item) => item.status === "scheduled").length,
    running: runs.filter((item) => item.status === "running").length,
  };

  return (
    <section className="space-y-6">
      <div className="flex flex-col gap-3 lg:flex-row lg:items-end lg:justify-between">
        <div>
          <h1 className="text-3xl font-semibold tracking-tight text-slate-950 dark:text-white">Panel admin</h1>
          <p className="mt-2 max-w-2xl text-sm text-slate-600 dark:text-slate-400">
            Salud operativa, configuración de IA, auditoría y control de fuentes.
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" onClick={() => bootstrapData.mutate()} disabled={bootstrapData.isPending}>
            <Database className={`h-4 w-4 ${bootstrapData.isPending ? "animate-pulse" : ""}`} />
            {bootstrapData.isPending ? "Importando..." : "Cargar datos iniciales"}
          </Button>
          <Button variant="outline" onClick={() => retrySources.mutate()} disabled={retrySources.isPending}>
            <RefreshCcw className={`h-4 w-4 ${retrySources.isPending ? "animate-spin" : ""}`} />
            {retrySources.isPending ? "Programando..." : "Reintentar fuentes degradadas"}
          </Button>
        </div>
      </div>

      <div className="grid gap-4 md:grid-cols-3">
        <AdminCard icon={ShieldCheck} title="Rol actual" value={me.data?.role ?? "admin"} detail={me.data?.email ?? ""} />
        <AdminCard icon={Database} title="Fuentes configuradas" value={String(sources.data?.length ?? 0)} detail="Incluye fuentes globales y de organización" />
        <AdminCard icon={WandSparkles} title="Tareas registradas" value={String(tasks.data?.length ?? 0)} detail="Scraping, IA, reportes y alertas" />
      </div>

      <Card>
        <CardHeader className="border-b border-slate-200 dark:border-slate-700 pb-4">
          <CardTitle className="flex items-center gap-2 text-slate-950 dark:text-white">
            <Sparkles className="h-4 w-4" />
            Funciones de IA
          </CardTitle>
          <CardDescription>Acciones batch sobre oportunidades y resúmenes semanales.</CardDescription>
        </CardHeader>
        <CardContent className="grid gap-3 pt-5 sm:grid-cols-2 lg:grid-cols-3">
          <ActionTile
            icon={Sparkles}
            title="Resumir oportunidades"
            description="Genera resúmenes con IA para las oportunidades activas que aún no tienen resumen (máx. 10 por lote para respetar la cuota gratuita de Gemini)."
            buttonLabel={summarizeAll.isPending ? "Resumiendo..." : "Resumir todas (10)"}
            onClick={() => summarizeAll.mutate()}
            disabled={summarizeAll.isPending}
          />
          <ActionTile
            icon={WandSparkles}
            title="Calcular compatibilidad"
            description="Calcula la compatibilidad con el perfil para las oportunidades que aún no han sido evaluadas (máx. 10 por lote)."
            buttonLabel={scoreAll.isPending ? "Calculando..." : "Calcular todas (10)"}
            onClick={() => scoreAll.mutate()}
            disabled={scoreAll.isPending}
          />
          <ActionTile
            icon={Mail}
            title="Enviar resumen semanal"
            description="Genera y envía manualmente el digest semanal a los administradores de la organización (últimos 7 días, top 5)."
            buttonLabel={sendDigest.isPending ? "Enviando..." : "Enviar resumen"}
            onClick={() => sendDigest.mutate()}
            disabled={sendDigest.isPending}
          />
          <ActionTile
            icon={WandSparkles}
            title="Matching por facultad (100)"
            description="Clasifica convocatorias abiertas pendientes contra los perfiles de las 4 facultades Colmayor."
            buttonLabel={runMatches.isPending ? "Calculando..." : "Ejecutar matching"}
            onClick={() => runMatches.mutate()}
            disabled={runMatches.isPending}
          />
          <ActionTile
            icon={Database}
            title="Deduplicar convocatorias"
            description="Unifica registros repetidos preservando favoritos, documentos y puntajes."
            buttonLabel={dedup.isPending ? "Deduplicando..." : "Deduplicar catálogo"}
            onClick={() => dedup.mutate()}
            disabled={dedup.isPending}
          />
          <ActionTile
            icon={Sparkles}
            title="Normalizar resúmenes ES (100)"
            description="Limpia y enriquece en español resúmenes cortos o con ruido técnico usando reglas locales."
            buttonLabel={enrichEs.isPending ? "Normalizando..." : "Normalizar español"}
            onClick={() => enrichEs.mutate()}
            disabled={enrichEs.isPending}
          />
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="border-b border-slate-200 dark:border-slate-700 pb-4">
          <CardTitle className="text-slate-950 dark:text-white">Miembros y roles de la organización</CardTitle>
          <CardDescription>Creá cuentas internas, generá enlaces de recuperación y gestioná permisos granulares.</CardDescription>
        </CardHeader>
        <CardContent className="space-y-4 overflow-x-auto pt-4">
          <form className="grid gap-2 md:grid-cols-4" onSubmit={(e) => inviteMember.mutate(e)}>
            <Input
              placeholder="Nombre completo *"
              value={invName}
              onChange={(e) => setInvName(e.target.value)}
              required
            />
            <Input
              type="email"
              placeholder="Correo institucional *"
              value={invEmail}
              onChange={(e) => setInvEmail(e.target.value)}
              required
            />
            <Select value={invRole} onChange={(e) => setInvRole(e.target.value)}>
              <option value="researcher">researcher</option>
              <option value="member">member</option>
              <option value="manager">manager</option>
              <option value="viewer">viewer</option>
              <option value="admin">admin</option>
            </Select>
            <Button type="submit" disabled={inviteMember.isPending}>
              <UserPlus className="h-4 w-4" />
              {inviteMember.isPending ? "Creando..." : "Crear usuario"}
            </Button>
          </form>

          {inviteOutput && (
            <div className="rounded-lg border border-[#b9e3e1] bg-[#e8f6f5]/60 p-3 text-xs dark:border-[#00b3af]/30 dark:bg-[#00b3af]/10">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="font-semibold">{inviteOutput.email}</span>
                <Button
                  size="sm"
                  variant="outline"
                  type="button"
                  onClick={() => {
                    if (typeof navigator !== "undefined" && navigator.clipboard) {
                      void navigator.clipboard.writeText(inviteOutput.resetUrl);
                      toast.success("Enlace copiado");
                    }
                  }}
                >
                  <Copy className="h-3.5 w-3.5" /> Copiar enlace
                </Button>
              </div>
              {inviteOutput.tempPassword && (
                <p className="mt-1">Clave temporal: <code className="font-mono font-semibold">{inviteOutput.tempPassword}</code></p>
              )}
              <p className="mt-1 truncate font-mono text-[11px]">{inviteOutput.resetUrl}</p>
            </div>
          )}

          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Nombre</TableHead>
                <TableHead>Correo</TableHead>
                <TableHead>Rol</TableHead>
                <TableHead>Acciones</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {(members.data ?? []).map((m) => (
                <TableRow key={m.id}>
                  <TableCell className="font-medium">{m.name}</TableCell>
                  <TableCell>{m.email}</TableCell>
                  <TableCell>
                    <Select
                      className="h-8 w-44"
                      value={m.role}
                      disabled={m.email === me.data?.email}
                      onChange={(e) => updateRole.mutate({ id: m.id, role: e.target.value })}
                    >
                      <option value="admin">admin</option>
                      <option value="manager">manager</option>
                      <option value="member">member</option>
                      <option value="researcher">researcher</option>
                      <option value="viewer">viewer</option>
                    </Select>
                  </TableCell>
                  <TableCell>
                    <div className="flex gap-1">
                      <Button
                        variant="outline"
                        size="sm"
                        type="button"
                        onClick={() => generateReset.mutate(m.id)}
                        disabled={generateReset.isPending}
                      >
                        <KeyRound className="h-3.5 w-3.5" /> Enlace clave
                      </Button>
                      <Button
                        variant="ghost"
                        size="icon"
                        type="button"
                        disabled={m.email === me.data?.email || removeMember.isPending}
                        onClick={() => removeMember.mutate(m.id)}
                      >
                        <Trash2 className="h-4 w-4 text-destructive" />
                      </Button>
                    </div>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </CardContent>
      </Card>

      <div className="grid gap-4 md:grid-cols-4">
        <MetricCard label="Fuentes sanas" value={healthCounts.healthy} detail="Operando con normalidad" />
        <MetricCard label="Fuentes degradadas" value={healthCounts.degraded} detail="Fallas parciales" />
        <MetricCard label="Fuentes fallando" value={healthCounts.failing} detail="Requieren revisión inmediata" />
        <MetricCard label="Fuentes inactivas" value={healthCounts.idle} detail="Sin corridas recientes" />
      </div>

      <div className="grid gap-4 md:grid-cols-2">
        <MetricCard label="Corridas exitosas" value={runCounts.success} detail="Últimas ejecuciones correctas" />
        <MetricCard label="Corridas con problema" value={runCounts.failed} detail="Fallidas, en cola o programadas" />
      </div>

      <Card>
        <CardHeader className="border-b border-slate-200 dark:border-slate-700 pb-4">
          <CardTitle className="flex items-center gap-2 text-slate-950 dark:text-white">
            <AlertTriangle className="h-4 w-4" />
            Fuentes con riesgo
          </CardTitle>
          <CardDescription>Fuentes degradadas, fallando o sin actividad reciente.</CardDescription>
        </CardHeader>
        <CardContent className="grid gap-3 pt-5 md:grid-cols-2">
          {healthItems.filter((item) => item.status !== "healthy").length > 0 ? (
            healthItems
              .filter((item) => item.status !== "healthy")
              .map((item) => (
                <div key={item.source_id} className="rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 p-4">
                  <div className="flex items-start justify-between gap-3">
                    <div>
                      <p className="text-sm font-medium text-slate-950 dark:text-white">{item.name}</p>
                      <p className="text-xs text-slate-500 dark:text-slate-400">{item.key}</p>
                    </div>
                    <Badge tone={item.status}>
                      {item.status === "degraded" ? "Degradada" : item.status === "failing" ? "Fallando" : item.status === "idle" ? "Inactiva" : item.status}
                    </Badge>
                  </div>
                  <div className="mt-3 grid gap-1 text-sm text-slate-700 dark:text-slate-300">
                    <p>Éxito: {Math.round(item.success_rate)}%</p>
                    <p>Fallos: {Math.round(item.failure_rate)}%</p>
                    <p>Ítems detectados: {item.recent_items_found}</p>
                    <p>Último éxito: {item.days_since_last_success ?? "Sin dato"} d</p>
                    <p className="truncate text-xs text-slate-500 dark:text-slate-400">{item.last_error ?? item.last_run_status ?? "Sin error reciente"}</p>
                  </div>
                </div>
              ))
          ) : (
            <div className="rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 p-4 text-sm text-slate-500 dark:text-slate-400">
              No hay fuentes con riesgo en este momento.
            </div>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="border-b border-slate-200 dark:border-slate-700 pb-4">
          <CardTitle className="flex items-center gap-2 text-slate-950 dark:text-white">
            <Activity className="h-4 w-4" />
            Corridas recientes
          </CardTitle>
          <CardDescription>Últimas ejecuciones de scraping con la fuente asociada.</CardDescription>
        </CardHeader>
        <CardContent className="overflow-x-auto pt-5">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Fuente</TableHead>
                <TableHead>Estado</TableHead>
                <TableHead>Encontradas</TableHead>
                <TableHead>Creadas</TableHead>
                <TableHead>Actualizadas</TableHead>
                <TableHead>Error</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {runs.slice(0, 10).map((run) => (
                <TableRow key={run.id}>
                  <TableCell>
                    <div>
                      <p className="font-medium text-slate-950 dark:text-white">{run.source_name}</p>
                      <p className="text-xs text-slate-500 dark:text-slate-400">{run.source_key}</p>
                    </div>
                  </TableCell>
                  <TableCell>
                    <Badge tone={run.status === "failed" ? "closed" : run.status === "scheduled" ? "closing_soon" : "open"}>{run.status}</Badge>
                  </TableCell>
                  <TableCell>{run.items_found}</TableCell>
                  <TableCell>{run.items_created}</TableCell>
                  <TableCell>{run.items_updated}</TableCell>
                  <TableCell className="max-w-80 truncate text-xs text-slate-500 dark:text-slate-400">{run.error_message ?? "Sin error"}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="border-b border-slate-200 dark:border-slate-700 pb-4">
          <CardTitle className="flex items-center gap-2 text-slate-950 dark:text-white">
            <ShieldCheck className="h-4 w-4" />
            Auditoría reciente
          </CardTitle>
          <CardDescription>Acciones sensibles y trazabilidad.</CardDescription>
        </CardHeader>
        <CardContent className="overflow-x-auto pt-5">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Acción</TableHead>
                <TableHead>Recurso</TableHead>
                <TableHead>ID</TableHead>
                <TableHead>Fecha</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {(auditLogs.data ?? []).map((log) => (
                <TableRow key={log.id}>
                  <TableCell className="font-medium">{log.action}</TableCell>
                  <TableCell>{log.resource_type}</TableCell>
                  <TableCell className="max-w-52 truncate text-xs text-slate-500 dark:text-slate-400">{log.resource_id ?? "n/a"}</TableCell>
                  <TableCell>{new Date(log.created_at).toLocaleString("es-CO")}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </CardContent>
      </Card>
    </section>
  );
}

function AdminCard({ icon: Icon, title, value, detail }: { icon: ElementType; title: string; value: string; detail: string }) {
  return (
    <Card>
      <CardContent className="flex items-center gap-4 p-5">
        <div className="flex h-11 w-11 items-center justify-center rounded-xl border border-cyan-400/15 bg-cyan-400/10 text-cyan-700 dark:text-cyan-200">
          <Icon className="h-5 w-5" />
        </div>
        <div>
          <p className="text-xs uppercase tracking-[0.18em] text-slate-500 dark:text-slate-400">{title}</p>
          <p className="text-lg font-semibold text-slate-950 dark:text-white">{value}</p>
          <p className="text-xs text-slate-500 dark:text-slate-400">{detail}</p>
        </div>
      </CardContent>
    </Card>
  );
}

function MetricCard({ label, value, detail }: { label: string; value: number; detail: string }) {
  return (
    <Card>
      <CardContent className="p-4">
        <p className="text-xs uppercase tracking-[0.18em] text-slate-500 dark:text-slate-400">{label}</p>
        <p className="mt-1 text-2xl font-semibold text-slate-950 dark:text-white">{value}</p>
        <p className="text-xs text-slate-500 dark:text-slate-400">{detail}</p>
      </CardContent>
    </Card>
  );
}

function ActionTile({
  icon: Icon,
  title,
  description,
  buttonLabel,
  onClick,
  disabled,
}: {
  icon: ElementType;
  title: string;
  description: string;
  buttonLabel: string;
  onClick: () => void;
  disabled: boolean;
}) {
  return (
    <div className="rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 p-4">
      <div className="flex items-center gap-2 text-slate-950 dark:text-white">
        <Icon className="h-4 w-4" />
        <p className="text-sm font-medium">{title}</p>
      </div>
      <p className="mt-2 text-xs leading-5 text-slate-500 dark:text-slate-400">{description}</p>
      <Button className="mt-3 w-full" variant="outline" onClick={onClick} disabled={disabled}>
        {buttonLabel}
      </Button>
    </div>
  );
}
