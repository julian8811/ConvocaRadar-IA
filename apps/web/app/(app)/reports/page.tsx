"use client";

import { Copy, Download, FileSpreadsheet, FileText, FileType, Link2, RefreshCcw, Trash2 } from "lucide-react";
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import { API_URL, api, downloadReport } from "@/lib/api";
import { FacultyMatrix } from "@/components/faculty/FacultyMatrix";
import type { Report, ReportFormat } from "@/lib/types";

const BOGOTA_TIMEZONE = "America/Bogota";
function fixEncoding(value: string) { try { return /Ã|Â/.test(value) ? decodeURIComponent(escape(value)) : value; } catch { return value; } }
function formatBogota(value: string) { return new Intl.DateTimeFormat("es-CO", { dateStyle: "medium", timeStyle: "short", timeZone: BOGOTA_TIMEZONE }).format(new Date(value)); }

const NAMED_ENTITIES: Record<string, string> = {
  "&middot;": "·",
  "&aacute;": "á",
  "&eacute;": "é",
  "&iacute;": "í",
  "&oacute;": "ó",
  "&uacute;": "ú",
  "&ntilde;": "ñ",
  "&Aacute;": "Á",
  "&Eacute;": "É",
  "&Iacute;": "Í",
  "&Oacute;": "Ó",
  "&Uacute;": "Ú",
  "&Ntilde;": "Ñ",
  "&le;": "≤",
  "&ge;": "≥",
  "&mdash;": "—",
  "&ndash;": "–",
  "&nbsp;": " ",
  "&amp;": "&",
  "&lt;": "<",
  "&gt;": ">",
  "&quot;": '"',
  "&#39;": "'",
  "&reg;": "®",
};

function decodeHtmlEntities(value: string): string {
  return value
    .replace(/&(?:middot|[AEIOUNaeiou]acute|[Nn]tilde|le|ge|mdash|ndash|nbsp|amp|lt|gt|quot|reg);|&#39;/g, (m) => NAMED_ENTITIES[m] ?? m)
    .replace(/&#(\d+);/g, (_, dec) => String.fromCharCode(Number(dec)))
    .replace(/&#x([0-9a-f]+);/gi, (_, hex) => String.fromCharCode(parseInt(hex, 16)));
}

function extractReportSnippet(html: string): string {
  const cleaned = fixEncoding(html)
    .replace(/<head[\s\S]*?<\/head>/gi, "")
    .replace(/<style[\s\S]*?<\/style>/gi, "")
    .replace(/<script[\s\S]*?<\/script>/gi, "")
    .replace(/<section class="print-cover"[\s\S]*?<\/section>/gi, "")
    .replace(/<div class="op-bar"[\s\S]*?<\/div>/gi, "")
    .replace(/<[^>]+>/g, " ");
  const text = decodeHtmlEntities(cleaned).replace(/\s+/g, " ").trim();
  return text.length > 320 ? `${text.slice(0, 320).trimEnd()}…` : text;
}

const formats: Array<{ format: ReportFormat; label: string; icon: typeof FileText }> = [
  { format: "html", label: "HTML", icon: FileText },
  { format: "pdf", label: "PDF", icon: FileType },
  { format: "csv", label: "CSV", icon: FileSpreadsheet },
  { format: "xlsx", label: "Excel", icon: FileSpreadsheet },
];

function formatLabel(value: string) {
  const map: Record<string, string> = {
    html: "HTML",
    pdf: "PDF",
    csv: "CSV",
    xlsx: "Excel",
  };
  return map[value] ?? value;
}

function extractCounts(html: string) {
  const num = (re: RegExp) => {
    const m = html.match(re);
    return m ? Number(m[1]) : null;
  };
  return {
    // legacy 8-stat grid first, operational priority bar (entities escaped) second
    total: num(/<span>Total<\/span><strong>(\d+)<\/strong>/) ?? num(/(\d+) en total</),
    urgentes: num(/Por cerrar &middot; (\d+)/) ?? num(/<span>Por cerrar<\/span><strong>(\d+)<\/strong>/),
    sinValidar: num(/Sin validar &middot; (\d+)/) ?? num(/<span>Sin validar<\/span><strong>(\d+)<\/strong>/),
  };
}

function ReportCard({ report }: { report: Report }) {
  const [linksOpen, setLinksOpen] = useState(false);
  const queryClient = useQueryClient();
  const shareLinks = useQuery({
    queryKey: ["report-share-links", report.id],
    queryFn: () => api.reportShareLinks(report.id),
    enabled: linksOpen,
  });
  const createShareLink = useMutation({
    mutationFn: () => api.createReportShareLink(report.id, { expires_in_days: 14 }),
    onSuccess: (created) => {
      toast.success("Enlace público creado (14 días)");
      void queryClient.invalidateQueries({ queryKey: ["report-share-links", report.id] });
      const url = `${API_URL}${created.share_path.replace(/^\/api\/v1/, "")}`;
      if (typeof navigator !== "undefined" && navigator.clipboard) {
        void navigator.clipboard.writeText(url).catch(() => {});
      }
    },
  });
  const revokeLink = useMutation({
    mutationFn: (linkId: string) => api.revokeReportShareLink(linkId),
    onSuccess: () => {
      toast.success("Enlace revocado");
      void queryClient.invalidateQueries({ queryKey: ["report-share-links", report.id] });
    },
  });
  const downloadLabel = `Descargar ${formatLabel(report.format)}`;
  const download = useMutation({
    mutationFn: () => downloadReport(report),
    onError: (error) => toast.error(error instanceof Error ? error.message : "No se pudo descargar"),
  });
  const regenerate = useMutation({
    mutationFn: () => api.regenerateReport(report.id),
    onSuccess: () => {
      toast.success("Reporte regenerado");
      queryClient.invalidateQueries({ queryKey: ["reports"] });
    },
    onError: (error) => toast.error(error instanceof Error ? error.message : "No se pudo regenerar"),
  });
  const remove = useMutation({
    mutationFn: () => api.deleteReport(report.id),
    onSuccess: () => {
      toast.success("Reporte eliminado");
      queryClient.invalidateQueries({ queryKey: ["reports"] });
    },
    onError: (error) => toast.error(error instanceof Error ? error.message : "No se pudo eliminar"),
  });

  return (
    <Card>
      <CardHeader className="border-b border-slate-200 dark:border-slate-700 pb-4">
        <CardTitle className="flex items-center justify-between gap-3 text-slate-950 dark:text-white">
          <span className="flex min-w-0 items-center gap-2">
            <FileText className="h-4 w-4 shrink-0" />
            <span className="truncate">{fixEncoding(report.title)}</span>
          </span>
          <Badge tone="medium">{formatLabel(report.format)}</Badge>
        </CardTitle>
        <CardDescription>
          Tipo: {fixEncoding(report.report_type)} · Generado: {formatBogota(report.generated_at)} · Estado: {report.status}
        </CardDescription>
        {(() => {
          const counts = extractCounts(report.html_content ?? "");
          if (counts.total == null && counts.urgentes == null && counts.sinValidar == null) return null;
          return (
            <div className="flex flex-wrap gap-1.5">
              {counts.total != null ? <Badge tone="medium">Total {counts.total}</Badge> : null}
              {counts.urgentes != null ? <Badge tone="closing_soon">Por cerrar {counts.urgentes}</Badge> : null}
              {counts.sinValidar != null ? <Badge tone="muted">Sin validar {counts.sinValidar}</Badge> : null}
            </div>
          );
        })()}
      </CardHeader>
      <CardContent className="space-y-4 pt-5">
        <div className="max-h-44 overflow-hidden rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-100/40 p-3 text-xs text-slate-700 dark:bg-slate-800/40 dark:text-slate-300">
          {extractReportSnippet(report.html_content ?? "")}
        </div>
        <div className="rounded-xl border border-dashed border-slate-200/80 bg-slate-50/60 p-4 dark:border-slate-700/80 dark:bg-slate-950/30">
          <p className="text-xs font-semibold uppercase tracking-[0.18em] text-slate-500 dark:text-slate-400">Descarga directa</p>
          <p className="mt-1 text-sm text-slate-700 dark:text-slate-300">
            Archivo listo para bajar en formato {formatLabel(report.format)}.
          </p>
          <div className="mt-3 flex flex-wrap gap-2">
            <Button variant="outline" onClick={() => download.mutate()} disabled={download.isPending}>
              <Download className="h-4 w-4" />
              {downloadLabel}
            </Button>
            <Button variant="outline" onClick={() => regenerate.mutate()} disabled={regenerate.isPending}>
              <RefreshCcw className="h-4 w-4" />
              Regenerar
            </Button>
            <Button variant="outline" onClick={() => setLinksOpen((v) => !v)}>
              <Link2 className="h-4 w-4" />
              Compartir
            </Button>
            <Button variant="outline" size="icon" title="Eliminar" onClick={() => remove.mutate()} disabled={remove.isPending}>
              <Trash2 className="h-4 w-4" />
            </Button>
          </div>
          {linksOpen && (
            <div className="mt-3 space-y-2 border-t border-slate-200 pt-3 text-xs dark:border-slate-700">
              <div className="flex items-center justify-between gap-2">
                <span className="font-semibold text-slate-600 dark:text-slate-300">Enlaces públicos (sin login)</span>
                <Button size="sm" variant="outline" onClick={() => createShareLink.mutate()} disabled={createShareLink.isPending}>
                  Crear enlace (14d)
                </Button>
              </div>
              {(shareLinks.data ?? []).map((link) => {
                const publicUrl = `${API_URL}${link.share_path.replace(/^\/api\/v1/, "")}`;
                return (
                  <div key={link.id} className="flex flex-wrap items-center justify-between gap-2 rounded border border-slate-200 bg-white p-2 dark:border-slate-700 dark:bg-slate-900">
                    <div className="min-w-0 flex-1">
                      <p className="truncate font-mono text-[11px]">{publicUrl}</p>
                      <p className="text-[11px] text-slate-500">
                        Vistas: {link.view_count} {link.revoked ? "· Revocado" : link.expires_at ? `· Expira ${link.expires_at.slice(0, 10)}` : ""}
                      </p>
                    </div>
                    <div className="flex gap-1">
                      <Button
                        size="icon"
                        variant="ghost"
                        title="Copiar URL"
                        onClick={() => {
                          if (typeof navigator !== "undefined" && navigator.clipboard) {
                            void navigator.clipboard.writeText(publicUrl);
                            toast.success("Enlace copiado");
                          }
                        }}
                      >
                        <Copy className="h-3.5 w-3.5" />
                      </Button>
                      {!link.revoked && (
                        <Button size="sm" variant="ghost" onClick={() => revokeLink.mutate(link.id)}>
                          Revocar
                        </Button>
                      )}
                    </div>
                  </div>
                );
              })}
              {shareLinks.data && shareLinks.data.length === 0 && (
                <p className="text-slate-500">Sin enlaces creados todavía.</p>
              )}
            </div>
          )}
        </div>
      </CardContent>
    </Card>
  );
}

export default function ReportsPage() {
  const queryClient = useQueryClient();
  const [bulletinFacultyId, setBulletinFacultyId] = useState("");
  const reports = useQuery({ queryKey: ["reports"], queryFn: api.reports });
  const faculties = useQuery({ queryKey: ["faculties"], queryFn: api.faculties });
  const createBulletin = useMutation({
    mutationFn: () =>
      api.createFacultyBulletin({
        faculty_id: bulletinFacultyId,
        create_share_link: true,
        expires_in_days: 14,
      }),
    onSuccess: (res) => {
      toast.success(`Boletín generado para ${res.faculty_name} (${res.opportunity_count} convocatorias)`);
      queryClient.invalidateQueries({ queryKey: ["reports"] });
    },
    onError: (err) => toast.error(err instanceof Error ? err.message : "No se pudo generar el boletín"),
  });
  const createReport = useMutation({
    mutationFn: (format: ReportFormat) =>
      api.createReport({
        title: `Reporte ejecutivo de convocatorias (${formatLabel(format)})`,
        format,
        report_type: "custom",
      }),
    onSuccess: () => {
      toast.success("Reporte generado");
      queryClient.invalidateQueries({ queryKey: ["reports"] });
    },
    onError: (error) => toast.error(error instanceof Error ? error.message : "No se pudo generar el reporte"),
  });

  return (
    <section className="space-y-6">
      <div className="flex flex-col gap-3 lg:flex-row lg:items-end lg:justify-between">
        <div>
          <h1 className="text-3xl font-semibold tracking-tight text-slate-950 dark:text-white">Reportes</h1>
          <p className="mt-2 max-w-2xl text-sm text-slate-600 dark:text-slate-400">
            Generación en HTML, PDF y exportaciones para dirección, análisis y seguimiento operativo.
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          {formats.map((item) => {
            const Icon = item.icon;
            return (
              <Button key={item.format} onClick={() => createReport.mutate(item.format)} disabled={createReport.isPending}>
                <Icon className="h-4 w-4" />
                {item.label}
              </Button>
            );
          })}
        </div>
      </div>
      {reports.isLoading ? <LoadingState label="Cargando reportes" /> : null}
      {reports.error ? <ErrorState message={reports.error.message} /> : null}
      {/* R3: la matriz vive acá, no en el home */}
      <div id="faculty-matrix">
        <FacultyMatrix />
      </div>
      <Card>
        <CardHeader className="border-b border-slate-200 pb-4 dark:border-slate-700">
          <CardTitle className="text-base">Boletín por Facultad con enlace compartible</CardTitle>
          <CardDescription>Genera un boletín HTML con las mejores oportunidades por facultad y un enlace público con expiración.</CardDescription>
        </CardHeader>
        <CardContent className="flex flex-wrap items-center gap-3 pt-4">
          <select
            className="h-10 min-w-[240px] rounded-md border border-slate-300 bg-white px-3 text-sm dark:border-slate-700 dark:bg-slate-900"
            value={bulletinFacultyId}
            onChange={(e) => setBulletinFacultyId(e.target.value)}
          >
            <option value="">Selecciona una facultad...</option>
            {(faculties.data?.faculties ?? []).map((fac) => (
              <option key={fac.id} value={fac.id}>{fac.name}</option>
            ))}
          </select>
          <Button
            disabled={!bulletinFacultyId || createBulletin.isPending}
            onClick={() => createBulletin.mutate()}
          >
            <Link2 className="h-4 w-4" />
            {createBulletin.isPending ? "Generando boletín..." : "Generar boletín + enlace (14d)"}
          </Button>
          {createBulletin.data?.share_link && (
            <span className="text-xs font-mono text-[#005652] dark:text-[#8ce5e2]">
              {API_URL}{createBulletin.data.share_link.share_path.replace(/^\/api\/v1/, "")}
            </span>
          )}
        </CardContent>
      </Card>
      {reports.data && reports.data.length === 0 ? (
        <EmptyState title="No hay reportes" detail="Genera un reporte HTML, PDF, CSV o Excel." />
      ) : null}
      <div className="grid gap-4 md:grid-cols-2">
        {(reports.data ?? []).map((report) => (
          <ReportCard key={report.id} report={report} />
        ))}
      </div>
    </section>
  );
}







