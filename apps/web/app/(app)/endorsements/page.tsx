"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Download, FileCheck2, Send, X } from "lucide-react";
import Link from "next/link";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import { api, downloadFromApi } from "@/lib/api";

const statusBadge: Record<string, "warning" | "default" | "success" | "danger"> = {
  pending: "warning",
  in_review: "default",
  faculty_approved: "default",
  approved: "success",
  rejected: "danger",
};

const statusLabel: Record<string, string> = {
  pending: "Pendiente",
  in_review: "En revisión",
  faculty_approved: "Visto bueno Decanatura",
  approved: "Aval aprobado",
  rejected: "Rechazado",
};

export default function EndorsementsPage() {
  const queryClient = useQueryClient();
  const [statusFilter, setStatusFilter] = useState("");
  const [opportunityId, setOpportunityId] = useState("");
  const [projectTitle, setProjectTitle] = useState("");
  const [researchGroup, setResearchGroup] = useState("");
  const [facultyId, setFacultyId] = useState("");
  const [summary, setSummary] = useState("");
  const [notesById, setNotesById] = useState<Record<string, string>>({});

  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const faculties = useQuery({ queryKey: ["faculties"], queryFn: api.faculties });
  const recentOpps = useQuery({
    queryKey: ["endorsement-opp-options"],
    queryFn: () => api.opportunities("?page=1&page_size=50"),
  });
  const list = useQuery({
    queryKey: ["endorsements", statusFilter],
    queryFn: () => api.endorsements(statusFilter || undefined),
  });

  const canReview = me.data?.role === "admin" || me.data?.role === "manager";

  const createReq = useMutation({
    mutationFn: (e: FormEvent) => {
      e.preventDefault();
      return api.createEndorsement(opportunityId, {
        project_title: projectTitle,
        research_group: researchGroup,
        faculty_id: facultyId || null,
        summary,
      });
    },
    onSuccess: () => {
      toast.success("Solicitud de aval enviada a Vicerrectoría / Dirección");
      setProjectTitle("");
      setResearchGroup("");
      setSummary("");
      void queryClient.invalidateQueries({ queryKey: ["endorsements"] });
    },
    onError: (err) => toast.error(err instanceof Error ? err.message : "No se pudo crear la solicitud"),
  });

  const reviewReq = useMutation({
    mutationFn: ({ id, status, notes }: { id: string; status: string; notes?: string }) =>
      api.reviewEndorsement(id, { status, reviewer_notes: notes }),
    onSuccess: () => {
      toast.success("Solicitud actualizada");
      void queryClient.invalidateQueries({ queryKey: ["endorsements"] });
      void queryClient.invalidateQueries({ queryKey: ["pipeline-board"] });
    },
    onError: (err) => toast.error(err instanceof Error ? err.message : "Sin permisos para aprobar"),
  });

  return (
    <section className="space-y-6">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <p className="text-xs uppercase tracking-[0.2em] text-[#005652] dark:text-[#8ce5e2]">
            Portal de investigadores y decanaturas
          </p>
          <h1 className="text-2xl font-bold flex items-center gap-2">
            <FileCheck2 className="h-6 w-6 text-[#005652]" /> Solicitudes de aval institucional
          </h1>
        </div>
        <Select className="h-9 w-56" value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
          <option value="">Todos los estados</option>
          <option value="pending">Pendientes</option>
          <option value="in_review">En revisión</option>
          <option value="faculty_approved">Visto bueno Decanatura</option>
          <option value="approved">Aprobadas</option>
          <option value="rejected">Rechazadas</option>
        </Select>
      </div>

      <Card>
        <CardHeader>
          <CardTitle className="text-base">Nueva solicitud de acompañamiento o aval</CardTitle>
        </CardHeader>
        <CardContent>
          <form className="grid gap-3 md:grid-cols-2" onSubmit={(e) => createReq.mutate(e)}>
            <Select
              required
              value={opportunityId}
              onChange={(e) => setOpportunityId(e.target.value)}
            >
              <option value="">Seleccioná la convocatoria objetivo</option>
              {(recentOpps.data?.items ?? []).map((o) => (
                <option key={o.id} value={o.id}>
                  {o.title.slice(0, 90)}
                </option>
              ))}
            </Select>
            <Select value={facultyId} onChange={(e) => setFacultyId(e.target.value)}>
              <option value="">Facultad (opcional)</option>
              {(faculties.data?.faculties ?? []).map((f) => (
                <option key={f.id} value={f.id}>
                  {f.name}
                </option>
              ))}
            </Select>
            <Input
              required
              placeholder="Título preliminar del proyecto"
              value={projectTitle}
              onChange={(e) => setProjectTitle(e.target.value)}
            />
            <Input
              placeholder="Grupo de investigación o unidad proponente"
              value={researchGroup}
              onChange={(e) => setResearchGroup(e.target.value)}
            />
            <Input
              className="md:col-span-2"
              placeholder="Resumen breve de alcance, aliados o necesidad de contrapartida"
              value={summary}
              onChange={(e) => setSummary(e.target.value)}
            />
            <div className="md:col-span-2 flex justify-end">
              <Button type="submit" disabled={!opportunityId || !projectTitle || createReq.isPending}>
                <Send className="h-4 w-4" /> Enviar solicitud de aval
              </Button>
            </div>
          </form>
        </CardContent>
      </Card>

      {list.isLoading ? (
        <LoadingState label="Cargando solicitudes" />
      ) : list.isError ? (
        <ErrorState
          message={list.error instanceof Error ? list.error.message : "Error cargando solicitudes"}
        />
      ) : !list.data || list.data.length === 0 ? (
        <EmptyState title="No hay solicitudes registradas" detail="Podés iniciar una solicitud desde el formulario superior o desde cualquier convocatoria." />
      ) : (
        <div className="space-y-3">
          {list.data.map((req) => (
            <Card key={req.id}>
              <CardContent className="flex flex-col gap-3 py-4 sm:flex-row sm:items-center sm:justify-between">
                <div className="space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge tone={req.status === "approved" ? "open" : req.status === "rejected" ? "closed" : "closing_soon"}>
                      {statusLabel[req.status] ?? req.status}
                    </Badge>
                    {req.faculty_name && <Badge tone="medium">{req.faculty_name}</Badge>}
                    {req.research_group && (
                      <span className="text-xs text-slate-500">Grupo: {req.research_group}</span>
                    )}
                  </div>
                  <p className="font-semibold">{req.project_title}</p>
                  <p className="text-xs text-slate-600 dark:text-slate-300">
                    Convocatoria:{" "}
                    <Link href={`/opportunities/${req.opportunity_id}`} className="underline">
                      {req.opportunity_title || req.opportunity_id}
                    </Link>{" "}
                    · Solicitante: {req.requester_name}
                  </p>
                  {req.summary && <p className="text-xs text-slate-500">{req.summary}</p>}
                  {req.reviewer_notes && (
                    <p className="text-xs text-[#005652] dark:text-[#8ce5e2]">
                      Nota de revisión: {req.reviewer_notes}
                    </p>
                  )}
                </div>
                <div className="flex shrink-0 flex-col items-end gap-2">
                  {(req.status === "faculty_approved" || req.status === "approved") && (
                    <div className="flex flex-wrap gap-2">
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() => downloadFromApi(`/endorsements/${req.id}/letter?format=pdf`, `carta-aval-${req.id.slice(0, 8)}.pdf`)}
                      >
                        <Download className="h-3.5 w-3.5" /> Carta PDF
                      </Button>
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() => downloadFromApi(`/endorsements/${req.id}/letter?format=docx`, `carta-aval-${req.id.slice(0, 8)}.docx`)}
                      >
                        <Download className="h-3.5 w-3.5" /> Carta DOCX
                      </Button>
                    </div>
                  )}
                  {canReview && req.status !== "approved" && (
                    <div className="flex flex-col items-end gap-2">
                      <Input
                        className="h-8 w-64 text-xs"
                        placeholder="Observaciones del revisor (opcional)..."
                        value={notesById[req.id] ?? ""}
                        onChange={(e) => setNotesById((prev) => ({ ...prev, [req.id]: e.target.value }))}
                      />
                      <div className="flex flex-wrap gap-2">
                        {req.status !== "faculty_approved" && (
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() =>
                              reviewReq.mutate({
                                id: req.id,
                                status: "faculty_approved",
                                notes: notesById[req.id]?.trim() || "Visto bueno de Decanatura (Nivel 1)",
                              })
                            }
                          >
                            <Check className="h-4 w-4" /> Visto bueno N1
                          </Button>
                        )}
                        {me.data?.role === "admin" && (
                          <Button
                            size="sm"
                            onClick={() =>
                              reviewReq.mutate({
                                id: req.id,
                                status: "approved",
                                notes: notesById[req.id]?.trim() || "Aval institucional definitivo otorgado",
                              })
                            }
                          >
                            <Check className="h-4 w-4" /> Aprobar aval final
                          </Button>
                        )}
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={() =>
                            reviewReq.mutate({
                              id: req.id,
                              status: "rejected",
                              notes: notesById[req.id]?.trim() || "Requiere ajustes antes de avalar",
                            })
                          }
                        >
                          <X className="h-4 w-4" /> Rechazar
                        </Button>
                      </div>
                    </div>
                  )}
                </div>
              </CardContent>
            </Card>
          ))}
        </div>
      )}
    </section>
  );
}
