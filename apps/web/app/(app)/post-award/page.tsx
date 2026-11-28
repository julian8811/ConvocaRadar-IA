"use client";

import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Award, CheckCircle2, Plus, Trash2 } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import { api } from "@/lib/api";
import type { DeliverableItem } from "@/lib/types";

const OUTCOME_LABELS: Record<string, { label: string; tone: string }> = {
  submitted: { label: "Radicada", tone: "medium" },
  under_review: { label: "En evaluación", tone: "review" },
  awarded: { label: "Adjudicada", tone: "healthy" },
  rejected: { label: "No seleccionada", tone: "destructive" },
  withdrawn: { label: "Retirada", tone: "muted" },
};

export default function PostAwardPage() {
  const qc = useQueryClient();
  const [filterOutcome, setFilterOutcome] = useState("");
  const [title, setTitle] = useState("");
  const [outcome, setOutcome] = useState("submitted");
  const [amount, setAmount] = useState("");
  const [currency, setCurrency] = useState("COP");
  const [feedback, setFeedback] = useState("");
  const [lessons, setLessons] = useState("");
  const [deliverableText, setDeliverableText] = useState("");

  const records = useQuery({
    queryKey: ["post-award", filterOutcome],
    queryFn: () => api.postAwardRecords(filterOutcome || undefined),
  });

  const createRecord = useMutation({
    mutationFn: () => {
      const deliverables: DeliverableItem[] = deliverableText
        .split("\n")
        .map((line) => line.trim())
        .filter(Boolean)
        .map((line) => ({ title: line, due_date: null, status: "pending", notes: "" }));
      return api.createPostAward({
        project_title: title.trim(),
        outcome,
        awarded_amount: amount ? Number(amount) : null,
        currency: currency.trim() || "COP",
        evaluator_feedback: feedback.trim(),
        lessons_learned: lessons.trim(),
        deliverables,
      });
    },
    onSuccess: () => {
      setTitle("");
      setAmount("");
      setFeedback("");
      setLessons("");
      setDeliverableText("");
      qc.invalidateQueries({ queryKey: ["post-award"] });
    },
  });

  const updateOutcome = useMutation({
    mutationFn: ({ id, nextOutcome }: { id: string; nextOutcome: string }) =>
      api.updatePostAward(id, { outcome: nextOutcome }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["post-award"] }),
  });

  const removeRecord = useMutation({
    mutationFn: (id: string) => api.deletePostAward(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["post-award"] }),
  });

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    if (!title.trim()) return;
    createRecord.mutate();
  }

  const list = records.data ?? [];
  const awardedCount = list.filter((r) => r.outcome === "awarded").length;
  const totalAwarded = list
    .filter((r) => r.outcome === "awarded" && typeof r.awarded_amount === "number")
    .reduce((acc, r) => acc + (r.awarded_amount ?? 0), 0);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold tracking-tight">Seguimiento Post-adjudicación</h1>
          <p className="text-sm text-muted-foreground">
            Registra resultados de evaluadores, entregables contractuales y lecciones aprendidas por postulación.
          </p>
        </div>
        <select
          className="h-10 rounded-md border border-input bg-background px-3 text-sm"
          value={filterOutcome}
          onChange={(e) => setFilterOutcome(e.target.value)}
        >
          <option value="">Todos los estados</option>
          <option value="submitted">Radicadas</option>
          <option value="under_review">En evaluación</option>
          <option value="awarded">Adjudicadas</option>
          <option value="rejected">No seleccionadas</option>
          <option value="withdrawn">Retiradas</option>
        </select>
      </div>

      <div className="grid gap-4 sm:grid-cols-3">
        <Card>
          <CardContent className="pt-5">
            <p className="text-xs font-medium uppercase text-muted-foreground">Registros totales</p>
            <p className="mt-1 text-2xl font-bold">{list.length}</p>
          </CardContent>
        </Card>
        <Card>
          <CardContent className="pt-5">
            <p className="text-xs font-medium uppercase text-muted-foreground">Propuestas adjudicadas</p>
            <p className="mt-1 text-2xl font-bold text-[#005652] dark:text-[#8ce5e2]">{awardedCount}</p>
          </CardContent>
        </Card>
        <Card>
          <CardContent className="pt-5">
            <p className="text-xs font-medium uppercase text-muted-foreground">Monto adjudicado acumulado</p>
            <p className="mt-1 text-2xl font-bold">{totalAwarded.toLocaleString("es-CO")}</p>
          </CardContent>
        </Card>
      </div>

      <div className="grid gap-6 lg:grid-cols-[360px_1fr]">
        <Card>
          <CardHeader>
            <CardTitle className="text-base">Nuevo seguimiento</CardTitle>
            <CardDescription>Documenta retroalimentación de pares y compromisos de ejecución.</CardDescription>
          </CardHeader>
          <CardContent>
            <form className="space-y-3" onSubmit={handleSubmit}>
              <Input placeholder="Título del proyecto o postulación *" value={title} onChange={(e) => setTitle(e.target.value)} required />
              <div className="grid grid-cols-2 gap-2">
                <select
                  className="h-10 rounded-md border border-input bg-background px-3 text-sm"
                  value={outcome}
                  onChange={(e) => setOutcome(e.target.value)}
                >
                  <option value="submitted">Radicada</option>
                  <option value="under_review">En evaluación</option>
                  <option value="awarded">Adjudicada</option>
                  <option value="rejected">No seleccionada</option>
                  <option value="withdrawn">Retirada</option>
                </select>
                <Input placeholder="Moneda (COP/USD)" value={currency} onChange={(e) => setCurrency(e.target.value)} />
              </div>
              <Input type="number" min="0" step="any" placeholder="Monto adjudicado (opcional)" value={amount} onChange={(e) => setAmount(e.target.value)} />
              <textarea
                className="min-h-20 w-full rounded-md border border-input bg-background p-3 text-sm"
                placeholder="Retroalimentación de evaluadores..."
                value={feedback}
                onChange={(e) => setFeedback(e.target.value)}
              />
              <textarea
                className="min-h-20 w-full rounded-md border border-input bg-background p-3 text-sm"
                placeholder="Lecciones aprendidas para futuras convocatorias..."
                value={lessons}
                onChange={(e) => setLessons(e.target.value)}
              />
              <textarea
                className="min-h-20 w-full rounded-md border border-input bg-background p-3 text-sm"
                placeholder="Entregables (uno por línea)..."
                value={deliverableText}
                onChange={(e) => setDeliverableText(e.target.value)}
              />
              <Button className="w-full" type="submit" disabled={createRecord.isPending}>
                <Plus className="mr-1.5 h-4 w-4" />
                {createRecord.isPending ? "Guardando..." : "Registrar seguimiento"}
              </Button>
            </form>
          </CardContent>
        </Card>

        <div className="space-y-3">
          {records.isLoading ? (
            <LoadingState label="Cargando seguimiento post-adjudicación..." />
          ) : records.isError ? (
            <ErrorState message="No fue posible cargar los registros post-adjudicación." />
          ) : list.length === 0 ? (
            <EmptyState title="Sin seguimientos registrados" detail="Registra propuestas enviadas o adjudicadas para construir aprendizaje institucional." />
          ) : (
            list.map((rec) => {
              const badge = OUTCOME_LABELS[rec.outcome] ?? { label: rec.outcome, tone: "muted" };
              return (
                <Card key={rec.id}>
                  <CardContent className="space-y-3 pt-5">
                    <div className="flex flex-wrap items-start justify-between gap-2">
                      <div>
                        <div className="flex flex-wrap items-center gap-2">
                          <Award className="h-4 w-4 text-[#005652]" />
                          <span className="font-semibold">{rec.project_title}</span>
                          <Badge tone={badge.tone}>{badge.label}</Badge>
                          {rec.awarded_amount ? (
                            <Badge tone="open">{rec.currency} {rec.awarded_amount.toLocaleString("es-CO")}</Badge>
                          ) : null}
                        </div>
                      </div>
                      <div className="flex items-center gap-2">
                        <select
                          className="h-8 rounded border border-input bg-background px-2 text-xs"
                          value={rec.outcome}
                          onChange={(e) => updateOutcome.mutate({ id: rec.id, nextOutcome: e.target.value })}
                        >
                          <option value="submitted">Radicada</option>
                          <option value="under_review">En evaluación</option>
                          <option value="awarded">Adjudicada</option>
                          <option value="rejected">No seleccionada</option>
                          <option value="withdrawn">Retirada</option>
                        </select>
                        <Button variant="ghost" size="sm" onClick={() => removeRecord.mutate(rec.id)}>
                          <Trash2 className="h-4 w-4 text-destructive" />
                        </Button>
                      </div>
                    </div>

                    {rec.evaluator_feedback ? (
                      <div className="rounded-md bg-muted/50 p-3 text-xs">
                        <span className="font-semibold">Evaluadores: </span>
                        {rec.evaluator_feedback}
                      </div>
                    ) : null}
                    {rec.lessons_learned ? (
                      <div className="rounded-md border border-[#b9e3e1] bg-[#e8f6f5]/50 p-3 text-xs dark:border-[#00b3af]/30 dark:bg-[#00b3af]/10">
                        <span className="font-semibold">Lecciones aprendidas: </span>
                        {rec.lessons_learned}
                      </div>
                    ) : null}
                    {rec.deliverables.length > 0 ? (
                      <div className="space-y-1">
                        <p className="text-xs font-medium text-muted-foreground">Entregables ({rec.deliverables.length}):</p>
                        <ul className="space-y-1 text-xs">
                          {rec.deliverables.map((d, idx) => (
                            <li key={`${rec.id}-del-${idx}`} className="flex items-center gap-2">
                              <CheckCircle2 className="h-3.5 w-3.5 text-[#005652]" />
                              <span>{d.title}</span>
                              <Badge tone="muted">{d.status}</Badge>
                            </li>
                          ))}
                        </ul>
                      </div>
                    ) : null}
                  </CardContent>
                </Card>
              );
            })
          )}
        </div>
      </div>
    </div>
  );
}
