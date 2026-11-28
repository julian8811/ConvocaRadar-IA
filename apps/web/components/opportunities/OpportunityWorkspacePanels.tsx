"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CheckCircle2,
  CheckSquare,
  Download,
  FileCheck2,
  FileSpreadsheet,
  FileText,
  History,
  MessageSquare,
  Plus,
  Send,
  ShieldCheck,
  Sparkles,
  Trash2,
  Users,
} from "lucide-react";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { api, downloadFromApi, downloadProposalDraftDocx } from "@/lib/api";
import { invalidateDashboardQueries } from "@/lib/dashboard-refresh";
import type {
  BudgetLineItem,
  EligibilityCheck,
  Opportunity,
  OpportunityQaResponse,
  ProposalBudget,
  ProposalDraft,
} from "@/lib/types";

const workflowStages = [
  { value: "review", label: "En evaluación" },
  { value: "approved", label: "Aprobada / Formulación" },
  { value: "drafting", label: "En redacción" },
  { value: "endorsement", label: "Aval institucional" },
  { value: "submitted", label: "Postulada" },
  { value: "won", label: "Adjudicada" },
  { value: "lost", label: "No seleccionada" },
  { value: "discarded", label: "Descartada" },
];

const fieldLabels: Record<string, string> = {
  close_date: "Fecha de cierre",
  open_date: "Fecha de apertura",
  status: "Estado",
};

export function OpportunityWorkspacePanels({ opportunity }: { opportunity: Opportunity }) {
  const queryClient = useQueryClient();
  const [newCheckLabel, setNewCheckLabel] = useState("");
  const [noteText, setNoteText] = useState("");
  const [qaQuestion, setQaQuestion] = useState("");
  const [qaAnswer, setQaAnswer] = useState<OpportunityQaResponse | null>(null);
  const [eligibility, setEligibility] = useState<EligibilityCheck | null>(null);
  const [endorseOpen, setEndorseOpen] = useState(false);
  const [endorseTitle, setEndorseTitle] = useState(() => `Propuesta Colmayor — ${opportunity.title.slice(0, 80)}`);
  const [endorseGroup, setEndorseGroup] = useState("");
  const [budgetCurrency, setBudgetCurrency] = useState(opportunity.funding_amount_currency || "COP");
  const [budgetItems, setBudgetItems] = useState<BudgetLineItem[]>([]);
  const [budgetNotes, setBudgetNotes] = useState("");
  const [budgetSeed, setBudgetSeed] = useState<ProposalBudget | null>(null);
  const [draftTitle, setDraftTitle] = useState("");
  const [draftContext, setDraftContext] = useState("");
  const [draftUseLlm, setDraftUseLlm] = useState(true);
  const [draftResult, setDraftResult] = useState<ProposalDraft | null>(null);

  const recommendedTeam = useQuery({
    queryKey: ["recommended-team", opportunity.id],
    queryFn: () => api.recommendedTeam(opportunity.id),
  });
  const budgetQuery = useQuery({
    queryKey: ["opportunity-budget", opportunity.id],
    queryFn: () => api.opportunityBudget(opportunity.id),
  });

  // The budget form is user-editable but seeded from the server payload, so the
  // seed is applied during render by comparing against the last seeded value
  // (React's "storing information from previous renders" pattern) instead of
  // from an effect. A refetch that replaces the query data reseeds the form.
  if (budgetQuery.data && budgetQuery.data !== budgetSeed) {
    setBudgetSeed(budgetQuery.data);
    setBudgetCurrency(budgetQuery.data.currency || "COP");
    setBudgetItems(budgetQuery.data.items || []);
    setBudgetNotes(budgetQuery.data.notes || "");
  }

  const autoFetchTdr = useMutation({
    mutationFn: () => api.autoFetchTdr(opportunity.id, { max_files: 3, run_analysis: true }),
    onSuccess: (res) => {
      toast.success(`TdR auto-descargados: ${res.downloaded.length}`);
      void queryClient.invalidateQueries({ queryKey: ["opportunity-documents", opportunity.id] });
    },
    onError: (err) => toast.error(err instanceof Error ? err.message : "No se pudieron descargar PDFs"),
  });

  const saveBudget = useMutation({
    mutationFn: () =>
      api.saveOpportunityBudget(opportunity.id, {
        currency: budgetCurrency,
        items: budgetItems,
        notes: budgetNotes,
      }),
    onSuccess: () => {
      toast.success("Presupuesto guardado");
      void queryClient.invalidateQueries({ queryKey: ["opportunity-budget", opportunity.id] });
    },
    onError: (err) => toast.error(err instanceof Error ? err.message : "No se pudo guardar el presupuesto"),
  });

  const generateDraft = useMutation({
    mutationFn: () =>
      api.proposalDraft(opportunity.id, {
        project_title: draftTitle.trim() || undefined,
        extra_context: draftContext.trim(),
        use_llm: draftUseLlm,
        format: "json",
      }),
    onSuccess: (res) => {
      setDraftResult(res);
      toast.success(`Borrador generado (${res.mode === "llm" ? "IA generativa" : "estructura base"})`);
    },
    onError: (err) => toast.error(err instanceof Error ? err.message : "Error generando borrador"),
  });

  const downloadDocxDraft = useMutation({
    mutationFn: () =>
      downloadProposalDraftDocx(opportunity.id, {
        project_title: draftTitle.trim() || undefined,
        extra_context: draftContext.trim(),
        use_llm: draftUseLlm,
      }),
    onSuccess: () => toast.success("Word (.docx) descargado"),
    onError: (err) => toast.error(err instanceof Error ? err.message : "Error exportando .docx"),
  });

  const matches = useQuery({
    queryKey: ["opportunity-matches", opportunity.id],
    queryFn: () => api.opportunityMatches(opportunity.id),
  });
  const revisions = useQuery({
    queryKey: ["opportunity-revisions", opportunity.id],
    queryFn: () => api.opportunityRevisions(opportunity.id),
  });
  const checklist = useQuery({
    queryKey: ["opportunity-checklist", opportunity.id],
    queryFn: () => api.checklist(opportunity.id),
  });
  const notes = useQuery({
    queryKey: ["opportunity-notes", opportunity.id],
    queryFn: () => api.notes(opportunity.id),
  });
  const members = useQuery({ queryKey: ["org-members"], queryFn: api.orgMembers });
  const faculties = useQuery({ queryKey: ["faculties"], queryFn: api.faculties });

  const recomputeMatches = useMutation({
    mutationFn: () => api.recomputeMatches(opportunity.id),
    onSuccess: (res) => {
      toast.success(`Afinidad calculada (${res.updated} ejes/facultades)`);
      void queryClient.invalidateQueries({ queryKey: ["opportunity-matches", opportunity.id] });
      void invalidateDashboardQueries(queryClient);
    },
    onError: (err) => toast.error(err instanceof Error ? err.message : "No se pudo calcular la afinidad"),
  });

  const runEligibility = useMutation({
    mutationFn: () => api.eligibilityCheck(opportunity.id),
    onSuccess: (res) => {
      setEligibility(res);
      toast.success(`Evaluación lista: ${res.verdict_label}`);
    },
    onError: (err) => toast.error(err instanceof Error ? err.message : "Error evaluando elegibilidad"),
  });

  const askQa = useMutation({
    mutationFn: (e: FormEvent) => {
      e.preventDefault();
      return api.askOpportunityQa(opportunity.id, qaQuestion);
    },
    onSuccess: (res) => setQaAnswer(res),
    onError: (err) => toast.error(err instanceof Error ? err.message : "Error consultando la convocatoria"),
  });

  const updateWorkflow = useMutation({
    mutationFn: (payload: Record<string, unknown>) => api.updateWorkflow(opportunity.id, payload),
    onSuccess: () => {
      toast.success("Asignación / etapa actualizada");
      void queryClient.invalidateQueries({ queryKey: ["opportunity", opportunity.id] });
      void queryClient.invalidateQueries({ queryKey: ["pipeline-board"] });
      void invalidateDashboardQueries(queryClient);
    },
    onError: (err) => toast.error(err instanceof Error ? err.message : "No se pudo actualizar"),
  });

  const addChecklist = useMutation({
    mutationFn: (e: FormEvent) => {
      e.preventDefault();
      return api.createChecklistItem(opportunity.id, { label: newCheckLabel, category: "document" });
    },
    onSuccess: () => {
      setNewCheckLabel("");
      void queryClient.invalidateQueries({ queryKey: ["opportunity-checklist", opportunity.id] });
    },
  });

  const toggleChecklist = useMutation({
    mutationFn: ({ id, completed }: { id: string; completed: boolean }) =>
      api.updateChecklistItem(opportunity.id, id, { completed }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["opportunity-checklist", opportunity.id] }),
  });

  const deleteChecklist = useMutation({
    mutationFn: (id: string) => api.deleteChecklistItem(opportunity.id, id),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["opportunity-checklist", opportunity.id] }),
  });

  const addNote = useMutation({
    mutationFn: (e: FormEvent) => {
      e.preventDefault();
      return api.createNote(opportunity.id, noteText);
    },
    onSuccess: () => {
      setNoteText("");
      void queryClient.invalidateQueries({ queryKey: ["opportunity-notes", opportunity.id] });
    },
  });

  const deleteNote = useMutation({
    mutationFn: (noteId: string) => api.deleteNote(opportunity.id, noteId),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["opportunity-notes", opportunity.id] }),
  });

  const requestEndorsement = useMutation({
    mutationFn: (e: FormEvent) => {
      e.preventDefault();
      return api.createEndorsement(opportunity.id, {
        project_title: endorseTitle,
        research_group: endorseGroup,
        faculty_id: opportunity.lead_faculty_id ?? null,
      });
    },
    onSuccess: () => {
      toast.success("Solicitud de aval registrada");
      setEndorseOpen(false);
    },
    onError: (err) => toast.error(err instanceof Error ? err.message : "No se pudo solicitar el aval"),
  });

  const verdictVariant =
    eligibility?.verdict === "go"
      ? "success"
      : eligibility?.verdict === "conditional"
        ? "warning"
        : "danger";

  return (
    <div className="space-y-4">
      {/* Semáforo Go / No-Go */}
      <Card>
        <CardHeader className="flex flex-row items-center justify-between border-b border-slate-200 pb-3 dark:border-slate-700">
          <CardTitle className="flex items-center gap-2 text-base">
            <ShieldCheck className="h-4 w-4 text-[#005652]" /> Semáforo de elegibilidad (Go / No-Go)
          </CardTitle>
          <Button size="sm" variant="outline" onClick={() => runEligibility.mutate()} disabled={runEligibility.isPending}>
            <Sparkles className="h-3.5 w-3.5" /> Evaluar ahora
          </Button>
        </CardHeader>
        <CardContent className="pt-4 text-sm space-y-2">
          {!eligibility ? (
            <p className="text-slate-500">Hacé clic en &quot;Evaluar ahora&quot; para validar si Colmayor cumple requisitos, aliados o plazos.</p>
          ) : (
            <>
              <div className="flex items-center gap-3">
                <Badge tone={eligibility.verdict === "go" ? "open" : eligibility.verdict === "conditional" ? "closing_soon" : "closed"}>{eligibility.verdict_label}</Badge>
                <span className="font-semibold">{eligibility.score}/100</span>
              </div>
              {eligibility.matched_strengths.length > 0 && (
                <p className="text-xs text-slate-600 dark:text-slate-300">
                  <strong>Facultades afines:</strong> {eligibility.matched_strengths.join(", ")}
                </p>
              )}
              {eligibility.partner_requirements.map((p) => (
                <p key={p} className="text-xs text-amber-700 dark:text-amber-300">• {p}</p>
              ))}
              {eligibility.blockers.map((b) => (
                <p key={b} className="text-xs text-red-600 dark:text-red-400">• {b}</p>
              ))}
              {eligibility.recommendations.map((r) => (
                <p key={r} className="text-xs text-slate-600 dark:text-slate-300">• {r}</p>
              ))}
            </>
          )}
        </CardContent>
      </Card>

      {/* Afinidad por facultad */}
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
              {matches.data.map((m) => (
                <div key={m.id} className="flex items-center justify-between rounded-lg border border-slate-200 p-2.5 text-xs dark:border-slate-800">
                  <div>
                    <p className="font-semibold">{m.faculty_name}</p>
                    <p className="text-slate-500">{m.axis_label}</p>
                  </div>
                  <Badge tone="high">{Math.round(m.final_score * 100)}%</Badge>
                </div>
              ))}
            </div>
          )}
        </CardContent>
      </Card>

      {/* Asignación y flujo colaborativo */}
      <Card>
        <CardHeader className="flex flex-row items-center justify-between border-b border-slate-200 pb-3 dark:border-slate-700">
          <CardTitle className="flex items-center gap-2 text-base">
            <Users className="h-4 w-4 text-[#005652]" /> Asignación institucional
          </CardTitle>
          <Button size="sm" variant="outline" onClick={() => setEndorseOpen((v) => !v)}>
            <FileCheck2 className="h-3.5 w-3.5" /> Solicitar aval
          </Button>
        </CardHeader>
        <CardContent className="grid gap-3 pt-4 sm:grid-cols-3 text-sm">
          <div>
            <label className="text-xs text-slate-500">Etapa</label>
            <Select
              value={opportunity.user_status}
              onChange={(e) => updateWorkflow.mutate({ user_status: e.target.value })}
            >
              {workflowStages.map((s) => (
                <option key={s.value} value={s.value}>
                  {s.label}
                </option>
              ))}
            </Select>
          </div>
          <div>
            <label className="text-xs text-slate-500">Responsable</label>
            <Select
              value={opportunity.assigned_to_user_id ?? ""}
              onChange={(e) => updateWorkflow.mutate({ assigned_to_user_id: e.target.value || null })}
            >
              <option value="">Sin asignar</option>
              {(members.data ?? []).map((u) => (
                <option key={u.id} value={u.id}>
                  {u.name}
                </option>
              ))}
            </Select>
          </div>
          <div>
            <label className="text-xs text-slate-500">Facultad líder</label>
            <Select
              value={opportunity.lead_faculty_id ?? ""}
              onChange={(e) => updateWorkflow.mutate({ lead_faculty_id: e.target.value || null })}
            >
              <option value="">Sin asignar</option>
              {(faculties.data?.faculties ?? []).map((f) => (
                <option key={f.id} value={f.id}>
                  {f.name}
                </option>
              ))}
            </Select>
          </div>
          {endorseOpen && (
            <form onSubmit={(e) => requestEndorsement.mutate(e)} className="sm:col-span-3 grid gap-2 rounded-lg border border-slate-200 p-3 dark:border-slate-800 sm:grid-cols-2">
              <Input
                required
                value={endorseTitle}
                onChange={(e) => setEndorseTitle(e.target.value)}
                placeholder="Título del proyecto"
              />
              <Input
                value={endorseGroup}
                onChange={(e) => setEndorseGroup(e.target.value)}
                placeholder="Grupo de investigación"
              />
              <div className="sm:col-span-2 flex justify-end gap-2">
                <Button type="button" size="sm" variant="ghost" onClick={() => setEndorseOpen(false)}>
                  Cancelar
                </Button>
                <Button type="submit" size="sm" disabled={requestEndorsement.isPending}>
                  Enviar solicitud de aval
                </Button>
              </div>
            </form>
          )}
        </CardContent>
      </Card>

      {/* Checklist interactivo */}
      <Card>
        <CardHeader className="border-b border-slate-200 pb-3 dark:border-slate-700">
          <CardTitle className="flex items-center gap-2 text-base">
            <CheckSquare className="h-4 w-4 text-[#005652]" /> Lista de chequeo de requisitos
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-3 pt-4 text-sm">
          <form onSubmit={(e) => addChecklist.mutate(e)} className="flex gap-2">
            <Input
              required
              placeholder="Agregar documento o requisito al checklist..."
              value={newCheckLabel}
              onChange={(e) => setNewCheckLabel(e.target.value)}
            />
            <Button type="submit" size="sm" disabled={!newCheckLabel.trim()}>
              <Plus className="h-4 w-4" />
            </Button>
          </form>
          <div className="space-y-2">
            {(checklist.data ?? []).map((it) => (
              <div key={it.id} className="flex items-center justify-between gap-2 rounded-lg border border-slate-200 px-3 py-2 dark:border-slate-800">
                <label className="flex items-center gap-2.5 cursor-pointer flex-1">
                  <input
                    type="checkbox"
                    checked={it.completed}
                    onChange={(e) => toggleChecklist.mutate({ id: it.id, completed: e.target.checked })}
                    className="h-4 w-4 accent-[#005652]"
                  />
                  <span className={it.completed ? "line-through text-slate-400" : ""}>{it.label}</span>
                </label>
                <Button variant="ghost" size="icon" onClick={() => deleteChecklist.mutate(it.id)}>
                  <Trash2 className="h-3.5 w-3.5 text-slate-400" />
                </Button>
              </div>
            ))}
            {(checklist.data ?? []).length === 0 && (
              <p className="text-xs text-slate-500">Sin ítems en el checklist.</p>
            )}
          </div>
        </CardContent>
      </Card>

      {/* Chat Q&A fundamentado */}
      <Card>
        <CardHeader className="border-b border-slate-200 pb-3 dark:border-slate-700">
          <CardTitle className="flex items-center gap-2 text-base">
            <Sparkles className="h-4 w-4 text-[#005652]" /> Preguntale a los Términos de Referencia
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-3 pt-4 text-sm">
          <form onSubmit={(e) => askQa.mutate(e)} className="flex gap-2">
            <Input
              required
              placeholder="Ej: ¿Qué rubros financia o exige contrapartida?"
              value={qaQuestion}
              onChange={(e) => setQaQuestion(e.target.value)}
            />
            <Button type="submit" size="sm" disabled={askQa.isPending || qaQuestion.trim().length < 3}>
              <Send className="h-4 w-4" /> Preguntar
            </Button>
          </form>
          {qaAnswer && (
            <div className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs space-y-2 dark:border-slate-800 dark:bg-slate-950/50">
              <p className="whitespace-pre-line font-medium">{qaAnswer.answer}</p>
              {qaAnswer.citations.length > 0 && (
                <div className="border-t border-slate-200 pt-2 dark:border-slate-800">
                  <p className="font-semibold text-slate-500">Fuentes citadas:</p>
                  {qaAnswer.citations.map((c, idx) => (
                    <p key={idx} className="text-slate-600 dark:text-slate-400">
                      [{c.source}] {c.excerpt}
                    </p>
                  ))}
                </div>
              )}
            </div>
          )}
        </CardContent>
      </Card>

      {/* Historial de enmiendas y prórrogas */}
      <Card>
        <CardHeader className="border-b border-slate-200 pb-3 dark:border-slate-700">
          <CardTitle className="flex items-center gap-2 text-base">
            <History className="h-4 w-4 text-[#005652]" /> Historial de enmiendas y prórrogas
          </CardTitle>
        </CardHeader>
        <CardContent className="pt-4 text-xs space-y-2">
          {!revisions.data || revisions.data.length === 0 ? (
            <p className="text-slate-500">No se registraron cambios recientes de fechas o estado en esta convocatoria.</p>
          ) : (
            revisions.data.map((rev) => (
              <div key={rev.id} className="rounded border border-slate-200 p-2.5 dark:border-slate-800">
                <p className="font-semibold">{fieldLabels[rev.field] ?? rev.field}</p>
                <p className="text-slate-600 dark:text-slate-300">
                  Antes: {rev.old_value ?? "N/D"} → Ahora: <strong>{rev.new_value ?? "N/D"}</strong>
                </p>
                <p className="text-slate-400">{new Date(rev.detected_at).toLocaleString("es-CO")}</p>
              </div>
            ))
          )}
        </CardContent>
      </Card>

      {/* Notas internas */}
      <Card>
        <CardHeader className="border-b border-slate-200 pb-3 dark:border-slate-700">
          <CardTitle className="flex items-center gap-2 text-base">
            <MessageSquare className="h-4 w-4 text-[#005652]" /> Notas internas del equipo
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-3 pt-4 text-sm">
          <form onSubmit={(e) => addNote.mutate(e)} className="flex gap-2">
            <Input
              required
              placeholder="Dejá una nota interna (usá @usuario para mencionar)..."
              value={noteText}
              onChange={(e) => setNoteText(e.target.value)}
            />
            <Button type="submit" size="sm" disabled={!noteText.trim()}>
              Publicar
            </Button>
          </form>
          <div className="space-y-2">
            {(notes.data ?? []).map((n) => (
              <div key={n.id} className="flex items-start justify-between gap-2 rounded-lg border border-slate-200 p-2.5 text-xs dark:border-slate-800">
                <div>
                  <p className="font-semibold">
                    {n.author_name}{" "}
                    <span className="font-normal text-slate-400">
                      · {new Date(n.created_at).toLocaleString("es-CO")}
                    </span>
                  </p>
                  <p className="mt-1 text-slate-700 dark:text-slate-300">{n.content}</p>
                </div>
                <Button variant="ghost" size="icon" onClick={() => deleteNote.mutate(n.id)}>
                  <Trash2 className="h-3.5 w-3.5 text-slate-400" />
                </Button>
              </div>
            ))}
            {(notes.data ?? []).length === 0 && (
              <p className="text-xs text-slate-500">Aún no hay notas internas registradas.</p>
            )}
          </div>
        </CardContent>
      </Card>

      {/* Equipos GrupLAC, Aliados y Auto-Fetch TdR */}
      <Card>
        <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2 border-b border-slate-200 pb-3 dark:border-slate-700">
          <CardTitle className="flex items-center gap-2 text-base">
            <Users className="h-4 w-4 text-[#005652]" /> Equipo y Aliados Recomendados
          </CardTitle>
          <Button
            size="sm"
            variant="outline"
            onClick={() => autoFetchTdr.mutate()}
            disabled={autoFetchTdr.isPending}
          >
            <Download className="h-4 w-4" />
            {autoFetchTdr.isPending ? "Buscando PDFs..." : "Auto-descargar TdR PDF"}
          </Button>
        </CardHeader>
        <CardContent className="space-y-3 pt-4 text-xs">
          {recommendedTeam.data ? (
            <>
              {recommendedTeam.data.alliance_notes.map((note, idx) => (
                <p key={idx} className="rounded border border-slate-200 bg-slate-50 p-2 dark:border-slate-800 dark:bg-slate-900">
                  {note}
                </p>
              ))}
              {recommendedTeam.data.recommended_groups.length > 0 && (
                <div className="space-y-1.5">
                  <p className="font-semibold text-slate-600 dark:text-slate-300">Grupos GrupLAC sugeridos</p>
                  {recommendedTeam.data.recommended_groups.map((item) => (
                    <div key={item.group.id} className="rounded border border-slate-200 p-2 dark:border-slate-800">
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-semibold">{item.group.name}</span>
                        <Badge tone="high">{Math.round(item.score)} pts</Badge>
                      </div>
                      <p className="mt-0.5 text-slate-500">{item.rationale}</p>
                    </div>
                  ))}
                </div>
              )}
              {recommendedTeam.data.recommended_partners.length > 0 && (
                <div className="space-y-1.5">
                  <p className="font-semibold text-slate-600 dark:text-slate-300">Aliados externos sugeridos</p>
                  {recommendedTeam.data.recommended_partners.map((item) => (
                    <div key={item.partner.id} className="rounded border border-slate-200 p-2 dark:border-slate-800">
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-semibold">{item.partner.name}</span>
                        <Badge tone="open">{Math.round(item.score)} pts</Badge>
                      </div>
                      <p className="mt-0.5 text-slate-500">{item.rationale}</p>
                    </div>
                  ))}
                </div>
              )}
            </>
          ) : (
            <p className="text-slate-500">Cargando recomendación de grupos y aliados...</p>
          )}
        </CardContent>
      </Card>

      {/* Planificador de Presupuesto y Contrapartida */}
      <Card>
        <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2 border-b border-slate-200 pb-3 dark:border-slate-700">
          <CardTitle className="flex items-center gap-2 text-base">
            <FileSpreadsheet className="h-4 w-4 text-[#005652]" /> Presupuesto y Contrapartida
          </CardTitle>
          <div className="flex gap-2">
            <Button
              size="sm"
              variant="outline"
              onClick={() =>
                downloadFromApi(
                  `/opportunities/${opportunity.id}/budget/export.xlsx`,
                  `presupuesto-${opportunity.id.slice(0, 8)}.xlsx`,
                )
              }
            >
              <Download className="h-4 w-4" /> Excel (.xlsx)
            </Button>
            <Button size="sm" onClick={() => saveBudget.mutate()} disabled={saveBudget.isPending}>
              {saveBudget.isPending ? "Guardando..." : "Guardar"}
            </Button>
          </div>
        </CardHeader>
        <CardContent className="space-y-3 pt-4 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            <Input
              className="w-24"
              value={budgetCurrency}
              onChange={(e) => setBudgetCurrency(e.target.value.toUpperCase())}
              placeholder="COP"
            />
            <Button
              size="sm"
              variant="outline"
              type="button"
              onClick={() =>
                setBudgetItems((prev) => [
                  ...prev,
                  {
                    rubro: "Talento humano",
                    description: "",
                    requested_amount: 0,
                    cofinancing_cash: 0,
                    cofinancing_inkind: 0,
                  },
                ])
              }
            >
              <Plus className="h-3.5 w-3.5" /> Agregar rubro
            </Button>
            {budgetQuery.data && (
              <span className="ml-auto font-medium text-slate-600 dark:text-slate-300">
                Total: {budgetQuery.data.total_project.toLocaleString("es-CO")} {budgetCurrency} · Contrapartida{" "}
                {budgetQuery.data.cofinancing_ratio_pct.toFixed(1)}%
              </span>
            )}
          </div>
          {budgetItems.map((row, idx) => (
            <div key={idx} className="grid gap-2 rounded border border-slate-200 p-2 sm:grid-cols-5 dark:border-slate-800">
              <Input
                placeholder="Rubro"
                value={row.rubro}
                onChange={(e) =>
                  setBudgetItems((prev) => prev.map((it, i) => (i === idx ? { ...it, rubro: e.target.value } : it)))
                }
              />
              <Input
                type="number"
                min="0"
                placeholder="Solicitado"
                value={row.requested_amount}
                onChange={(e) =>
                  setBudgetItems((prev) =>
                    prev.map((it, i) => (i === idx ? { ...it, requested_amount: Number(e.target.value) || 0 } : it)),
                  )
                }
              />
              <Input
                type="number"
                min="0"
                placeholder="Efectivo"
                value={row.cofinancing_cash}
                onChange={(e) =>
                  setBudgetItems((prev) =>
                    prev.map((it, i) => (i === idx ? { ...it, cofinancing_cash: Number(e.target.value) || 0 } : it)),
                  )
                }
              />
              <Input
                type="number"
                min="0"
                placeholder="Especie"
                value={row.cofinancing_inkind}
                onChange={(e) =>
                  setBudgetItems((prev) =>
                    prev.map((it, i) => (i === idx ? { ...it, cofinancing_inkind: Number(e.target.value) || 0 } : it)),
                  )
                }
              />
              <Button
                variant="ghost"
                size="sm"
                type="button"
                onClick={() => setBudgetItems((prev) => prev.filter((_, i) => i !== idx))}
              >
                <Trash2 className="h-3.5 w-3.5 text-destructive" />
              </Button>
            </div>
          ))}
        </CardContent>
      </Card>

      {/* Copiloto de Propuesta */}
      <Card>
        <CardHeader className="border-b border-slate-200 pb-3 dark:border-slate-700">
          <CardTitle className="flex items-center gap-2 text-base">
            <FileText className="h-4 w-4 text-[#005652]" /> Copiloto de Borrador de Propuesta
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-3 pt-4 text-xs">
          <div className="grid gap-2 sm:grid-cols-2">
            <Input
              placeholder="Título tentativo del proyecto (opcional)"
              value={draftTitle}
              onChange={(e) => setDraftTitle(e.target.value)}
            />
            <Input
              placeholder="Enfoque / problema / población objetivo (opcional)"
              value={draftContext}
              onChange={(e) => setDraftContext(e.target.value)}
            />
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <label className="flex items-center gap-2 text-xs text-slate-600 dark:text-slate-300">
              <input
                type="checkbox"
                checked={draftUseLlm}
                onChange={(e) => setDraftUseLlm(e.target.checked)}
                className="h-4 w-4 accent-[#005652]"
              />
              Usar IA generativa (LLM)
            </label>
            <Button size="sm" onClick={() => generateDraft.mutate()} disabled={generateDraft.isPending}>
              <Sparkles className="h-4 w-4" />
              {generateDraft.isPending ? "Generando borrador..." : "Generar borrador según rúbrica"}
            </Button>
            <Button
              size="sm"
              variant="outline"
              onClick={() => downloadDocxDraft.mutate()}
              disabled={downloadDocxDraft.isPending}
            >
              <Download className="h-4 w-4" />
              {downloadDocxDraft.isPending ? "Generando .docx..." : "Word (.docx)"}
            </Button>
            {draftResult && (
              <Button
                size="sm"
                variant="outline"
                onClick={() => {
                  const blob = new Blob([draftResult.markdown], { type: "text/markdown;charset=utf-8" });
                  const url = window.URL.createObjectURL(blob);
                  const a = document.createElement("a");
                  a.href = url;
                  a.download = `borrador-propuesta-${opportunity.id.slice(0, 8)}.md`;
                  a.click();
                  window.URL.revokeObjectURL(url);
                }}
              >
                <Download className="h-4 w-4" /> Descargar .md
              </Button>
            )}
          </div>
          {draftResult && (
            <div className="space-y-2 rounded-lg border border-slate-200 bg-slate-50 p-3 dark:border-slate-800 dark:bg-slate-950/50">
              <p className="font-semibold">{draftResult.project_title}</p>
              {draftResult.sections.map((sec, idx) => (
                <div key={idx} className="space-y-1 border-t border-slate-200 pt-2 dark:border-slate-800">
                  <p className="font-semibold text-[#005652] dark:text-[#8ce5e2]">{sec.heading}</p>
                  <p className="whitespace-pre-line text-slate-700 dark:text-slate-300">{sec.content}</p>
                </div>
              ))}
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
