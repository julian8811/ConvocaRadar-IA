"use client";

import {
  ArrowLeft,
  Calendar,
  CheckCircle2,
  Download,
  ExternalLink,
  FileCheck,
  FileText,
  Gauge,
  Paperclip,
  Pencil,
  RefreshCw,
  ShieldAlert,
  Sparkles,
  Star,
  Trash2,
  Upload,
  X,
} from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useState, type ElementType, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";

import { OpportunityNarrativeFields } from "@/components/opportunities/OpportunityNarrativeFields";
import { OpportunityWorkspacePanels } from "@/components/opportunities/OpportunityWorkspacePanels";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { ErrorState, LoadingState } from "@/components/ui/state";
import { api, downloadFromApi, downloadOpportunityDocument, uploadOpportunityDocument } from "@/lib/api";
import { invalidateDashboardQueries } from "@/lib/dashboard-refresh";
import { decodeVisibleText } from "@/lib/text";
import { liveOpportunityStatus } from "@/lib/opportunity-status";
import type { OpportunityDocument, TdrAnalysis } from "@/lib/types";

const workflowStatuses = ["review", "apply", "discarded", "submitted", "won", "lost"];
const workflowLabels: Record<string, string> = {
  review: "Revisar",
  apply: "Aplicar",
  discarded: "Descartada",
  submitted: "Enviada",
  won: "Ganada",
  lost: "Perdida",
};

function statusLabel(status: string) {
  const map: Record<string, string> = {
    open: "Abierta",
    closed: "Cerrada",
    closing_soon: "Por cerrar",
    unknown: "Sin validar",
  };
  return map[status] ?? status;
}

function isValidExternalUrl(value: string | null | undefined) {
  if (!value) return false;
  try {
    const parsed = new URL(value);
    return (parsed.protocol === "http:" || parsed.protocol === "https:") && parsed.hostname.length > 0;
  } catch {
    return false;
  }
}

/**
 * Opens a source-provided link only when its scheme is http/https. Anything
 * else (javascript:, data:, mailto:, ...) is dropped silently: the value comes
 * from a scraped source, so it must never reach window.open unchecked.
 */
function openExternalUrl(value: string | null | undefined) {
  if (!value || !isValidExternalUrl(value)) return;
  window.open(value, "_blank", "noopener,noreferrer");
}

function isNoiseTitle(title: string) {
  const normalized = title
    .replace(/&#(\d+);/g, (_, code) => String.fromCharCode(Number(code)))
    .replace(/&#x([0-9a-fA-F]+);/g, (_, code) => String.fromCharCode(Number.parseInt(code, 16)))
    .replace(/&amp;/g, "&")
    .replace(/\s+/g, " ")
    .trim();
  return normalized.includes("@") || normalized.toLowerCase().startsWith("http://") || normalized.toLowerCase().startsWith("https://");
}

function formatFunding(amount: number | null, currency: string | null, raw: string | null) {
  if (amount !== null) {
    return new Intl.NumberFormat("es-CO", {
      style: currency ? "currency" : "decimal",
      currency: currency || undefined,
      maximumFractionDigits: 0,
    }).format(amount);
  }
  const cleaned = decodeVisibleText(raw ?? "", "").trim();
  return cleaned && cleaned.length <= 80 ? cleaned : "Por validar";
}

export default function OpportunityDetailPage() {
  const params = useParams<{ id: string }>();
  const queryClient = useQueryClient();
  const opportunity = useQuery({
    queryKey: ["opportunity", params.id],
    queryFn: () => api.opportunity(params.id),
  });
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const isCurator = me.data?.role === "admin" || me.data?.role === "manager";
  const [editOpen, setEditOpen] = useState(false);
  const [editTitle, setEditTitle] = useState("");
  const [editEntity, setEditEntity] = useState("");
  const [editCountry, setEditCountry] = useState("");
  const [editCloseDate, setEditCloseDate] = useState("");
  const [editAmountVal, setEditAmountVal] = useState("");
  const [editAmountRaw, setEditAmountRaw] = useState("");
  const [editUrl, setEditUrl] = useState("");
  const [editSummary, setEditSummary] = useState("");

  const curateMutation = useMutation({
    mutationFn: (e: FormEvent) => {
      e.preventDefault();
      return api.updateOpportunity(params.id, {
        title: editTitle.trim(),
        entity: editEntity.trim(),
        country: editCountry.trim(),
        close_date: editCloseDate ? `${editCloseDate}T23:59:59` : null,
        funding_amount_value: editAmountVal ? Number(editAmountVal) : null,
        funding_amount_raw: editAmountRaw.trim() || null,
        official_url: editUrl.trim() || null,
        summary: editSummary.trim(),
      });
    },
    onSuccess: () => {
      toast.success("Ficha curada y actualizada");
      setEditOpen(false);
      queryClient.invalidateQueries({ queryKey: ["opportunity", params.id] });
      queryClient.invalidateQueries({ queryKey: ["opportunities"] });
      void invalidateDashboardQueries(queryClient);
    },
    onError: (err) => toast.error(err instanceof Error ? err.message : "No se pudo actualizar la ficha"),
  });
  const scores = useQuery({
    queryKey: ["opportunity-scores", params.id],
    queryFn: () => api.scores(params.id),
  });
  const [tdrAnalysis, setTdrAnalysis] = useState<TdrAnalysis | null>(null);
  const documents = useQuery({
    queryKey: ["opportunity-documents", params.id],
    queryFn: () => api.opportunityDocuments(params.id),
  });

  const reanalyze = useMutation({
    mutationFn: () => api.reanalyzeOpportunity(params.id, true),
    onSuccess: () => {
      toast.success("Convocatoria reanalizada con IA");
      queryClient.invalidateQueries({ queryKey: ["opportunity", params.id] });
      queryClient.invalidateQueries({ queryKey: ["opportunity-scores", params.id] });
      void invalidateDashboardQueries(queryClient);
    },
    onError: (err) => toast.error(err instanceof Error ? err.message : "No se pudo reanalizar"),
  });

  const checkUrls = useMutation({
    mutationFn: () => api.checkOpportunityUrls(params.id),
    onSuccess: (res) => {
      toast.success(
        `URL oficial: ${res.official_url ? "accesible" : "no disponible"} · Postulación: ${res.application_url ? "accesible" : "N/D"}`,
      );
    },
    onError: () => toast.error("No se pudieron verificar los enlaces"),
  });

  const analyzeDoc = useMutation({
    mutationFn: (docId: string) => api.analyzeDocument(params.id, docId),
    onSuccess: (res) => {
      setTdrAnalysis(res);
      toast.success("Documento TdR analizado");
    },
    onError: (err) => toast.error(err instanceof Error ? err.message : "No se pudo analizar el documento"),
  });

  const calculateScore = useMutation({
    mutationFn: () => api.score(params.id),
    onSuccess: () => {
      toast.success("Compatibilidad recalculada");
      queryClient.invalidateQueries({ queryKey: ["opportunity-scores", params.id] });
      void invalidateDashboardQueries(queryClient);
    },
    onError: (error) => toast.error(error instanceof Error ? error.message : "No se pudo calcular la compatibilidad"),
  });

  const updateStatus = useMutation({
    mutationFn: (status: string) => api.setOpportunityStatus(params.id, status),
    onSuccess: () => {
      toast.success("Estado actualizado");
      queryClient.invalidateQueries({ queryKey: ["opportunity", params.id] });
      queryClient.invalidateQueries({ queryKey: ["opportunities"] });
      void invalidateDashboardQueries(queryClient);
    },
    onError: (error) => toast.error(error instanceof Error ? error.message : "No se pudo actualizar el estado"),
  });

  const toggleFavorite = useMutation({
    mutationFn: () => {
      const current = opportunity.data?.is_favorite ?? false;
      return current ? api.unfavorite(params.id) : api.favorite(params.id);
    },
    onSuccess: () => {
      toast.success("Seguimiento actualizado");
      queryClient.invalidateQueries({ queryKey: ["opportunity", params.id] });
      queryClient.invalidateQueries({ queryKey: ["opportunities"] });
      void invalidateDashboardQueries(queryClient);
    },
    onError: (error) => toast.error(error instanceof Error ? error.message : "No se pudo actualizar el seguimiento"),
  });

  const uploadDocument = useMutation({
    mutationFn: (file: File) => uploadOpportunityDocument(params.id, file),
    onSuccess: () => {
      toast.success("Documento cargado");
      queryClient.invalidateQueries({ queryKey: ["opportunity-documents", params.id] });
    },
    onError: (error) => toast.error(error instanceof Error ? error.message : "No se pudo cargar el documento"),
  });

  const deleteDocument = useMutation({
    mutationFn: (documentId: string) => api.deleteOpportunityDocument(documentId),
    onSuccess: () => {
      toast.success("Documento eliminado");
      queryClient.invalidateQueries({ queryKey: ["opportunity-documents", params.id] });
    },
    onError: (error) => toast.error(error instanceof Error ? error.message : "No se pudo eliminar el documento"),
  });

  const downloadDocument = useMutation({
    mutationFn: downloadOpportunityDocument,
    onError: (error) => toast.error(error instanceof Error ? error.message : "No se pudo descargar el documento"),
  });

  function submitDocument(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const file = form.get("file");
    if (file instanceof File && file.size > 0) {
      uploadDocument.mutate(file);
      event.currentTarget.reset();
    }
  }

  if (opportunity.isLoading) return <LoadingState label="Cargando detalle" />;
  if (opportunity.error) return <ErrorState message={opportunity.error.message} />;

  const item = opportunity.data;
  const latestScore = scores.data?.[0];

  if (!item) return null;
  if (isNoiseTitle(item.title)) {
    return <ErrorState message="Esta convocatoria parece ser ruido del scraping y no tiene una ficha válida." />;
  }
  const officialUrl = item.official_url && isValidExternalUrl(item.official_url) ? item.official_url : null;
  const applicationUrl = item.application_url && isValidExternalUrl(item.application_url) ? item.application_url : null;
  const displayStatus = liveOpportunityStatus(item.status, item.close_date);

  return (
    <section className="space-y-6">
      <Link href="/opportunities" className="inline-flex items-center gap-2 text-sm text-slate-500 hover:text-cyan-700 dark:text-slate-400 dark:hover:text-cyan-200">
        <ArrowLeft className="h-4 w-4" />
        Volver a convocatorias
      </Link>

      <div className="flex flex-col gap-4 lg:flex-row lg:items-start lg:justify-between">
        <div>
          <div className="mb-3 flex flex-wrap gap-2">
            <Badge tone={displayStatus}>{statusLabel(displayStatus)}</Badge>
            {item.categories.map((category) => (
              <Badge key={category} tone="medium">
                {category}
              </Badge>
            ))}
          </div>
          <h1 className="max-w-4xl text-3xl font-semibold tracking-tight text-slate-950 dark:text-white">{decodeVisibleText(item.title, "Convocatoria sin título")}</h1>
          <p className="mt-2 text-sm text-slate-600 dark:text-slate-400">
            {item.entity} · {item.country} · {item.source_id ? "Fuente verificada" : "Sin fuente"} · Apertura:{" "}
            {item.open_date ? new Date(item.open_date).toLocaleDateString("es-CO") : "Sin fecha"} · Cierre:{" "}
            {item.close_date ? new Date(item.close_date).toLocaleDateString("es-CO") : "Sin fecha"}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button variant={item.is_favorite ? "default" : "outline"} onClick={() => toggleFavorite.mutate()} disabled={toggleFavorite.isPending}>
            <Star className="h-4 w-4" />
            {item.is_favorite ? "Seguimiento activo" : "Marcar seguimiento"}
          </Button>
          <Button variant="secondary" onClick={() => calculateScore.mutate()} disabled={calculateScore.isPending}>
            <Gauge className="h-4 w-4" />
            {calculateScore.isPending ? "Calculando..." : "Calcular compatibilidad"}
          </Button>
          <Button variant="outline" onClick={() => reanalyze.mutate()} disabled={reanalyze.isPending}>
            <RefreshCw className={`h-4 w-4 ${reanalyze.isPending ? "animate-spin" : ""}`} />
            Reanalizar IA
          </Button>
          <Button variant="outline" onClick={() => checkUrls.mutate()} disabled={checkUrls.isPending}>
            <CheckCircle2 className="h-4 w-4" />
            Verificar enlaces
          </Button>
          {isCurator && (
            <Button
              variant="outline"
              onClick={() => {
                setEditTitle(item.title);
                setEditEntity(item.entity);
                setEditCountry(item.country);
                setEditCloseDate(item.close_date ? item.close_date.slice(0, 10) : "");
                setEditAmountVal(item.funding_amount_value !== null ? String(item.funding_amount_value) : "");
                setEditAmountRaw(item.funding_amount_raw ?? "");
                setEditUrl(item.official_url ?? "");
                setEditSummary(item.summary ?? "");
                setEditOpen(true);
              }}
            >
              <Pencil className="h-4 w-4" /> Editar ficha
            </Button>
          )}
          <Button
            variant="outline"
            onClick={() => downloadFromApi(`/opportunities/${item.id}/calendar.ics`, `convocatoria-${item.id.slice(0, 8)}.ics`)}
          >
            <Calendar className="h-4 w-4" />
            .ics
          </Button>
          <Button
            variant="outline"
            onClick={() => downloadFromApi(`/opportunities/${item.id}/brief?format=html`, `ficha-${item.id.slice(0, 8)}.html`)}
          >
            <FileText className="h-4 w-4" />
            Ficha ejecutiva
          </Button>
          {officialUrl ? (
            <Button variant="outline" onClick={() => openExternalUrl(officialUrl)}>
              <ExternalLink className="h-4 w-4" />
              Ir a la fuente oficial
            </Button>
          ) : applicationUrl ? (
            <Button variant="outline" onClick={() => openExternalUrl(applicationUrl)}>
              <ExternalLink className="h-4 w-4" />
              Ir a la postulación
            </Button>
          ) : (
            <Button variant="outline" disabled title="No hay una URL oficial confirmada para esta convocatoria">
              <ExternalLink className="h-4 w-4" />
              Enlace no disponible
            </Button>
          )}
        </div>
      </div>

      <div className="grid gap-4 lg:grid-cols-[1.6fr_1fr]">
        <div className="space-y-4">
          <Card>
            <CardHeader className="border-b border-slate-200 dark:border-slate-700 pb-4">
              <CardTitle className="flex items-center gap-2 text-slate-950 dark:text-white">
                <Sparkles className="h-4 w-4" />
                Resumen de IA
              </CardTitle>
            </CardHeader>
            <CardContent className="pt-5 text-sm leading-6 text-slate-700 dark:text-slate-300">
              {decodeVisibleText(item.summary, "Sin resumen disponible.")}
            </CardContent>
          </Card>

          <OpportunityNarrativeFields
            description={item.description ?? ""}
            open_date={item.open_date}
            eligible_applicants={item.eligible_applicants ?? []}
            evaluation_criteria={item.evaluation_criteria ?? []}
            restrictions={item.restrictions ?? []}
          />

          <InfoList title="Requisitos" icon={FileCheck} items={item.requirements} empty="No se han identificado requisitos." />
          <InfoList title="Documentos requeridos" icon={FileCheck} items={item.documents_required} empty="No se han identificado documentos." />

          <DocumentsCard
            documents={documents.data ?? []}
            isLoading={documents.isLoading}
            onSubmit={submitDocument}
            onDownload={(document) => downloadDocument.mutate(document)}
            onDelete={(documentId) => deleteDocument.mutate(documentId)}
            onAnalyze={(documentId) => analyzeDoc.mutate(documentId)}
            tdrAnalysis={tdrAnalysis}
            isUploading={uploadDocument.isPending}
            isDeleting={deleteDocument.isPending}
            isDownloading={downloadDocument.isPending}
            isAnalyzing={analyzeDoc.isPending}
          />

          <OpportunityWorkspacePanels opportunity={item} />
        </div>

        <div className="space-y-4">
          <Card>
            <CardHeader className="border-b border-slate-200 dark:border-slate-700 pb-4">
              <CardTitle className="flex items-center gap-2 text-slate-950 dark:text-white">
                <Gauge className="h-4 w-4" />
                Compatibilidad
              </CardTitle>
            </CardHeader>
            <CardContent className="space-y-4 pt-5 text-sm">
              {scores.isLoading ? (
                <p className="text-slate-500 dark:text-slate-400">Cargando compatibilidad...</p>
              ) : latestScore ? (
                <>
                  <div className="flex items-center justify-between">
                    <span className="text-slate-500 dark:text-slate-400">Puntaje</span>
                    <span className="text-2xl font-semibold text-slate-950 dark:text-white">{Math.round(latestScore.score)}</span>
                  </div>
                  <div className="h-2 overflow-hidden rounded-full bg-slate-200 dark:bg-slate-700">
                    <div className="h-2 rounded-full bg-cyan-500" style={{ width: `${Math.min(latestScore.score, 100)}%` }} />
                  </div>
                  <Badge tone={latestScore.priority}>{latestScore.priority}</Badge>
                  <InfoMini title="Razones" items={latestScore.reasons} />
                  <InfoMini title="Alertas" items={latestScore.warnings} />
                </>
              ) : (
                <p className="text-slate-500 dark:text-slate-400">Aún no hay compatibilidad calculada para esta convocatoria.</p>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="border-b border-slate-200 dark:border-slate-700 pb-4">
              <CardTitle className="text-slate-950 dark:text-white">Datos clave</CardTitle>
            </CardHeader>
            <CardContent className="space-y-3 pt-5 text-sm">
              <KeyValue label="Monto" value={formatFunding(item.funding_amount_value, item.funding_amount_currency, item.funding_amount_raw)} />
              <KeyValue
                label="Apertura"
                value={item.open_date ? new Date(item.open_date).toLocaleDateString("es-CO") : "Sin fecha"}
              />
              <KeyValue label="Estado interno" value={workflowLabels[item.user_status] ?? item.user_status} />
              <KeyValue label="Temas" value={item.topics.join(", ") || "Sin temas"} />
              <KeyValue label="Región" value={item.region ?? "Sin región"} />
              <KeyValue label="Idioma" value={item.language ?? "No indicado"} />
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="border-b border-slate-200 dark:border-slate-700 pb-4">
              <CardTitle className="text-slate-950 dark:text-white">Seguimiento</CardTitle>
            </CardHeader>
            <CardContent className="grid grid-cols-2 gap-2 pt-5">
              {workflowStatuses.map((status) => (
                <Button
                  key={status}
                  variant={item.user_status === status ? "default" : "outline"}
                  size="sm"
                  disabled={updateStatus.isPending}
                  onClick={() => updateStatus.mutate(status)}
                >
                  {workflowLabels[status]}
                </Button>
              ))}
            </CardContent>
          </Card>

          <InfoList title="Riesgos" icon={ShieldAlert} items={item.risk_flags} empty="No se detectaron riesgos." />
        </div>
      </div>

      {editOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4">
          <Card className="max-h-[90vh] w-full max-w-2xl overflow-y-auto">
            <CardHeader className="flex flex-row items-center justify-between border-b border-slate-200 dark:border-slate-700">
              <CardTitle>Curación manual de ficha</CardTitle>
              <Button variant="ghost" size="icon" onClick={() => setEditOpen(false)}>
                <X className="h-4 w-4" />
              </Button>
            </CardHeader>
            <CardContent className="pt-4">
              <form className="space-y-3" onSubmit={(e) => curateMutation.mutate(e)}>
                <Input placeholder="Título *" value={editTitle} onChange={(e) => setEditTitle(e.target.value)} required />
                <div className="grid gap-2 sm:grid-cols-2">
                  <Input placeholder="Entidad *" value={editEntity} onChange={(e) => setEditEntity(e.target.value)} required />
                  <Input placeholder="País *" value={editCountry} onChange={(e) => setEditCountry(e.target.value)} required />
                </div>
                <div className="grid gap-2 sm:grid-cols-3">
                  <Input type="date" value={editCloseDate} onChange={(e) => setEditCloseDate(e.target.value)} />
                  <Input type="number" step="any" placeholder="Monto numérico" value={editAmountVal} onChange={(e) => setEditAmountVal(e.target.value)} />
                  <Input placeholder="Monto texto (ej. COP 150M)" value={editAmountRaw} onChange={(e) => setEditAmountRaw(e.target.value)} />
                </div>
                <Input placeholder="URL oficial (https://...)" value={editUrl} onChange={(e) => setEditUrl(e.target.value)} />
                <textarea
                  className="min-h-24 w-full rounded-md border border-slate-300 bg-white p-3 text-sm dark:border-slate-700 dark:bg-slate-900"
                  placeholder="Resumen institucional en español..."
                  value={editSummary}
                  onChange={(e) => setEditSummary(e.target.value)}
                />
                <div className="flex justify-end gap-2">
                  <Button type="button" variant="outline" onClick={() => setEditOpen(false)}>Cancelar</Button>
                  <Button type="submit" disabled={curateMutation.isPending}>
                    {curateMutation.isPending ? "Guardando..." : "Guardar cambios"}
                  </Button>
                </div>
              </form>
            </CardContent>
          </Card>
        </div>
      )}
    </section>
  );
}

function DocumentsCard({
  documents,
  isLoading,
  onSubmit,
  onDownload,
  onDelete,
  onAnalyze,
  tdrAnalysis,
  isUploading,
  isDeleting,
  isDownloading,
  isAnalyzing,
}: {
  documents: OpportunityDocument[];
  isLoading: boolean;
  onSubmit: (event: FormEvent<HTMLFormElement>) => void;
  onDownload: (document: OpportunityDocument) => void;
  onDelete: (documentId: string) => void;
  onAnalyze: (documentId: string) => void;
  tdrAnalysis: TdrAnalysis | null;
  isUploading: boolean;
  isDeleting: boolean;
  isDownloading: boolean;
  isAnalyzing: boolean;
}) {
  return (
    <Card>
      <CardHeader className="border-b border-slate-200 dark:border-slate-700 pb-4">
        <CardTitle className="flex items-center gap-2 text-slate-950 dark:text-white">
          <Paperclip className="h-4 w-4" />
          Adjuntos
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-4 pt-5">
        <form className="flex flex-col gap-2 sm:flex-row" onSubmit={onSubmit}>
          <Input name="file" type="file" accept=".pdf,.html,.txt,.docx,.xlsx" required />
          <Button disabled={isUploading}>
            <Upload className="h-4 w-4" />
            Subir
          </Button>
        </form>
        {isLoading ? <p className="text-sm text-slate-500 dark:text-slate-400">Cargando documentos...</p> : null}
        {!isLoading && documents.length === 0 ? <p className="text-sm text-slate-500 dark:text-slate-400">No hay adjuntos cargados.</p> : null}
        <div className="space-y-2">
          {documents.map((document) => (
            <div key={document.id} className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 p-3">
              <div className="min-w-0">
                <p className="truncate text-sm font-medium text-slate-950 dark:text-white">{decodeVisibleText(document.file_name, "Documento")}</p>
                <p className="text-xs text-slate-500 dark:text-slate-400">
                  {document.file_type} · {new Date(document.created_at).toLocaleString("es-CO")}
                </p>
              </div>
              <div className="flex gap-2">
                <Button variant="outline" size="sm" title="Analizar TdR" disabled={isAnalyzing} onClick={() => onAnalyze(document.id)}>
                  <Sparkles className="h-3.5 w-3.5" /> Analizar TdR
                </Button>
                <Button variant="outline" size="icon" title="Descargar" disabled={isDownloading} onClick={() => onDownload(document)}>
                  <Download className="h-4 w-4" />
                </Button>
                <Button variant="outline" size="icon" title="Eliminar" disabled={isDeleting} onClick={() => onDelete(document.id)}>
                  <Trash2 className="h-4 w-4" />
                </Button>
              </div>
            </div>
          ))}
        </div>
        {tdrAnalysis && (
          <div className="rounded-lg border border-cyan-200 bg-cyan-50/40 p-3 text-xs space-y-2 dark:border-cyan-800 dark:bg-cyan-950/30">
            <p className="font-semibold">Análisis TdR: {tdrAnalysis.file_name}</p>
            <p>{tdrAnalysis.summary}</p>
            {tdrAnalysis.cofinancing_required && <p><strong>Contrapartida:</strong> {tdrAnalysis.cofinancing_required}</p>}
            {tdrAnalysis.eligible_expenses.length > 0 && <p><strong>Rubros:</strong> {tdrAnalysis.eligible_expenses.slice(0, 3).join(" · ")}</p>}
            {tdrAnalysis.incompatibilities.length > 0 && <p><strong>Restricciones:</strong> {tdrAnalysis.incompatibilities.slice(0, 3).join(" · ")}</p>}
          </div>
        )}
      </CardContent>
    </Card>
  );
}

function KeyValue({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-center justify-between gap-4 border-b border-slate-200 dark:border-slate-700 pb-2">
      <span className="text-slate-500 dark:text-slate-400">{label}</span>
      <span className="text-right font-medium text-slate-950 dark:text-white">{value}</span>
    </div>
  );
}

function InfoMini({ title, items }: { title: string; items: string[] }) {
  if (!items.length) return null;
  return (
    <div>
      <p className="mb-2 text-xs font-medium uppercase tracking-[0.18em] text-slate-500 dark:text-slate-400">{title}</p>
      <ul className="space-y-1 text-slate-700 dark:text-slate-300">
        {items.map((item) => (
          <li key={item}>- {item}</li>
        ))}
      </ul>
    </div>
  );
}

function InfoList({ title, icon: Icon, items, empty }: { title: string; icon: ElementType; items: string[]; empty: string }) {
  return (
    <Card>
      <CardHeader className="border-b border-slate-200 dark:border-slate-700 pb-4">
        <CardTitle className="flex items-center gap-2 text-slate-950 dark:text-white">
          <Icon className="h-4 w-4" />
          {title}
        </CardTitle>
      </CardHeader>
      <CardContent className="pt-5">
        {items.length ? (
          <ul className="space-y-2 text-sm text-slate-700 dark:text-slate-300">
            {items.map((item) => (
              <li key={item} className="rounded-lg bg-slate-100 px-3 py-2 dark:bg-slate-800">
                {item}
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-sm text-slate-500 dark:text-slate-400">{empty}</p>
        )}
      </CardContent>
    </Card>
  );
}
