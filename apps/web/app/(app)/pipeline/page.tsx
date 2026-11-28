"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Calendar, CheckSquare, ExternalLink, Kanban, UserRound } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Select } from "@/components/ui/select";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import { api } from "@/lib/api";

const stageOptions = [
  { value: "review", label: "En evaluación" },
  { value: "approved", label: "Aprobada / Formulación" },
  { value: "drafting", label: "En redacción" },
  { value: "endorsement", label: "Aval institucional" },
  { value: "submitted", label: "Postulada" },
  { value: "won", label: "Adjudicada" },
  { value: "lost", label: "No seleccionada" },
];

export default function PipelinePage() {
  const queryClient = useQueryClient();
  const [facultyFilter, setFacultyFilter] = useState("");
  const [assigneeFilter, setAssigneeFilter] = useState("");

  const board = useQuery({
    queryKey: ["pipeline-board", facultyFilter, assigneeFilter],
    queryFn: () => {
      const params = new URLSearchParams();
      if (facultyFilter) params.set("faculty_id", facultyFilter);
      if (assigneeFilter) params.set("assigned_to_user_id", assigneeFilter);
      const qs = params.toString();
      return api.pipelineBoard(qs ? `?${qs}` : "");
    },
  });

  const moveStage = useMutation({
    mutationFn: ({ id, payload }: { id: string; payload: Record<string, unknown> }) =>
      api.updateWorkflow(id, payload),
    onSuccess: () => {
      toast.success("Estado de postulación actualizado");
      void queryClient.invalidateQueries({ queryKey: ["pipeline-board"] });
      void queryClient.invalidateQueries({ queryKey: ["dashboard-roi"] });
    },
    onError: (err) => toast.error(err instanceof Error ? err.message : "No se pudo actualizar el estado"),
  });

  return (
    <section className="space-y-6">
      <div className="flex flex-col gap-4 md:flex-row md:items-center md:justify-between">
        <div>
          <p className="text-xs uppercase tracking-[0.2em] text-[#005652] dark:text-[#8ce5e2]">
            Gestión colaborativa
          </p>
          <h1 className="text-2xl font-bold flex items-center gap-2">
            <Kanban className="h-6 w-6 text-[#005652]" /> Pipeline de postulaciones
          </h1>
          <p className="text-sm text-slate-600 dark:text-slate-300">
            Mové oportunidades por etapa, asigná responsables y seguí el avance de documentos requeridos.
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Select
            className="h-9 w-48"
            value={facultyFilter}
            onChange={(e) => setFacultyFilter(e.target.value)}
          >
            <option value="">Todas las facultades</option>
            {(board.data?.faculties ?? []).map((f) => (
              <option key={f.id} value={f.id}>
                {f.name}
              </option>
            ))}
          </Select>
          <Select
            className="h-9 w-48"
            value={assigneeFilter}
            onChange={(e) => setAssigneeFilter(e.target.value)}
          >
            <option value="">Todos los responsables</option>
            {(board.data?.members ?? []).map((m) => (
              <option key={m.id} value={m.id}>
                {m.name}
              </option>
            ))}
          </Select>
        </div>
      </div>

      {board.isLoading ? (
        <LoadingState label="Cargando tablero Kanban" />
      ) : board.isError ? (
        <ErrorState
          message={board.error instanceof Error ? board.error.message : "Error cargando el tablero"}
        />
      ) : !board.data || board.data.columns.every((c) => c.count === 0) ? (
        <EmptyState
          title="Sin convocatorias en el tablero"
          detail="Cambiá los filtros o asigná una convocatoria desde su ficha de detalle."
        />
      ) : (
        <div className="grid gap-4 overflow-x-auto pb-4 md:grid-cols-2 xl:grid-cols-4">
          {board.data.columns.map((col) => (
            <Card key={col.stage} className="flex min-h-[260px] flex-col">
              <CardHeader className="border-b border-slate-200 pb-3 dark:border-slate-800">
                <div className="flex items-center justify-between gap-2">
                  <CardTitle className="text-sm font-semibold">{col.label}</CardTitle>
                  <Badge tone="medium">{col.count}</Badge>
                </div>
              </CardHeader>
              <CardContent className="flex-1 space-y-3 pt-3">
                {col.items.length === 0 ? (
                  <p className="text-xs text-slate-400">Sin convocatorias en esta etapa.</p>
                ) : (
                  col.items.map((item) => (
                    <div
                      key={item.id}
                      className="rounded-lg border border-slate-200 bg-slate-50/70 p-3 text-xs dark:border-slate-800 dark:bg-slate-950/40"
                    >
                      <Link
                        href={`/opportunities/${item.id}`}
                        className="font-semibold text-slate-900 hover:text-[#005652] dark:text-white line-clamp-2"
                      >
                        {item.title}
                      </Link>
                      <p className="mt-1 text-slate-500">
                        {item.entity} · {item.country}
                      </p>
                      <div className="mt-2 flex flex-wrap gap-1.5">
                        {item.lead_faculty_name && (
                          <Badge tone="medium" className="text-[10px]">
                            {item.lead_faculty_name}
                          </Badge>
                        )}
                        {item.close_date && (
                          <span className="inline-flex items-center gap-1 text-[11px] text-slate-600 dark:text-slate-300">
                            <Calendar className="h-3 w-3" /> {item.close_date.slice(0, 10)}
                          </span>
                        )}
                        {item.checklist_total > 0 && (
                          <span className="inline-flex items-center gap-1 text-[11px] text-slate-600 dark:text-slate-300">
                            <CheckSquare className="h-3 w-3" /> {item.checklist_done}/{item.checklist_total}
                          </span>
                        )}
                      </div>
                      <div className="mt-2.5 flex items-center gap-1.5">
                        <Select
                          aria-label={`Etapa para ${item.title}`}
                          className="h-7 flex-1 text-[11px]"
                          value={col.stage}
                          onChange={(e) =>
                            moveStage.mutate({ id: item.id, payload: { user_status: e.target.value } })
                          }
                        >
                          {stageOptions.map((opt) => (
                            <option key={opt.value} value={opt.value}>
                              {opt.label}
                            </option>
                          ))}
                        </Select>
                        <Link
                          href={`/opportunities/${item.id}`}
                          className="inline-flex h-7 w-7 items-center justify-center rounded border border-slate-200 bg-white hover:bg-slate-100 dark:border-slate-700 dark:bg-slate-900"
                          title="Abrir ficha"
                        >
                          <ExternalLink className="h-3.5 w-3.5" />
                        </Link>
                      </div>
                      {item.assigned_to_name && (
                        <p className="mt-1.5 inline-flex items-center gap-1 text-[11px] text-slate-500">
                          <UserRound className="h-3 w-3" /> {item.assigned_to_name}
                        </p>
                      )}
                    </div>
                  ))
                )}
              </CardContent>
            </Card>
          ))}
        </div>
      )}
    </section>
  );
}
