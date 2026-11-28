"use client";

import { Calendar, ChevronDown, ChevronLeft, ChevronRight, ChevronUp, Columns, Download, Eye, Plus, Sparkles, Star, Trash2, X } from "lucide-react";
import Link from "next/link";
import { useMemo, useState, useSyncExternalStore } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { api, downloadFromApi } from "@/lib/api";
import { invalidateDashboardQueries } from "@/lib/dashboard-refresh";
import { decodeVisibleText } from "@/lib/text";
import { liveOpportunityStatus } from "@/lib/opportunity-status";
import type { Opportunity, OpportunityCompareItem } from "@/lib/types";

const statuses = [
  { value: "", label: "Todos los estados" },
  { value: "open", label: "Abiertas" },
  { value: "closing_soon", label: "Cierran pronto" },
  { value: "closed", label: "Cerradas" },
  { value: "unknown", label: "Sin fecha" },
];

const statusOrder: Record<string, number> = {
  open: 0,
  closing_soon: 1,
  unknown: 2,
  closed: 3,
};

function subscribeToLocation() {
  return () => {};
}

function getLocationSearch() {
  return window.location.search;
}

function getServerLocationSearch() {
  return "";
}

function translateOpportunityStatus(status: string) {
  const map: Record<string, string> = {
    open: "Abierta",
    closing_soon: "Cierre próximo",
    closed: "Cerrada",
    unknown: "Sin fecha",
  };
  return map[status] ?? status;
}

function formatAmount(value: string | null) {
  if (!value) return "Por validar";
  const trimmed = value.trim();
  if (!trimmed) return "Por validar";
  if (trimmed.length > 90 || trimmed.startsWith("{") || trimmed.startsWith("[")) return "Por validar";
  return trimmed;
}

function cleanSummary(value: string | null | undefined) {
  const text = decodeVisibleText(value, "Sin resumen.");
  if (/color: white|\.box-address|display: flex/i.test(text)) return "Sin resumen.";
  return text;
}

function sortItems(items: Opportunity[]) {
  return [...items].sort((a, b) => {
    const statusDiff = (statusOrder[a.status] ?? 99) - (statusOrder[b.status] ?? 99);
    if (statusDiff !== 0) return statusDiff;
    const aDate = a.close_date ? new Date(a.close_date).getTime() : Number.POSITIVE_INFINITY;
    const bDate = b.close_date ? new Date(b.close_date).getTime() : Number.POSITIVE_INFINITY;
    if (aDate !== bDate) return aDate - bDate;
    return a.title.localeCompare(b.title, "es");
  });
}

export default function OpportunitiesPage() {
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState("open");
  // D1: por defecto solo verificadas (plazo conocido + confianza > 0.3).
  const [verifiedOnly, setVerifiedOnly] = useState(true);
  const [country, setCountry] = useState("");
  const [category, setCategory] = useState("");
  const [faculty, setFaculty] = useState("");
  const [axis, setAxis] = useState("");
  const [closeDateFrom, setCloseDateFrom] = useState("");
  const [closeDateTo, setCloseDateTo] = useState("");
  const [minAmount, setMinAmount] = useState("");
  const [maxAmount, setMaxAmount] = useState("");
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [sector, setSector] = useState("");
  const [closingWindow, setClosingWindow] = useState("");
  const [sortBy, setSortBy] = useState("");
  const [onlyAmount, setOnlyAmount] = useState(false);
  const [onlyFavorites, setOnlyFavorites] = useState(false);
  const [semanticMode, setSemanticMode] = useState(false);
  const [compareItems, setCompareItems] = useState<OpportunityCompareItem[] | null>(null);
  const [quickCaptureOpen, setQuickCaptureOpen] = useState(false);
  const [qcUrl, setQcUrl] = useState("");
  const [qcTitle, setQcTitle] = useState("");
  const [qcEntity, setQcEntity] = useState("");
  const [qcText, setQcText] = useState("");
  const [page, setPage] = useState(1);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const pageSize = 10;
  const queryClient = useQueryClient();
  const actionLinkClass =
    "inline-flex h-9 w-9 items-center justify-center rounded-md border border-slate-300 bg-white text-slate-900 shadow-sm transition-colors hover:bg-slate-50 hover:text-slate-950 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100 dark:hover:bg-slate-800";

  const locationSearch = useSyncExternalStore(
    subscribeToLocation,
    getLocationSearch,
    getServerLocationSearch,
  );
  const [appliedLocationSearch, setAppliedLocationSearch] = useState("");
  if (locationSearch !== appliedLocationSearch) {
    // Deep-link seeds are applied during render by comparing against the last
    // applied query string (React's "storing information from previous
    // renders" pattern). useSyncExternalStore keeps the browser-only value out
    // of the effect phase and out of the hydration render: SSR and hydration
    // use the "" server snapshot, the real query string lands in the render
    // right after hydration, exactly when the previous effect used to run.
    setAppliedLocationSearch(locationSearch);
    const sp = new URLSearchParams(locationSearch);
    const sem = sp.get("semantic");
    if (sem) {
      setSearch(sem);
      setSemanticMode(true);
    }
    const qUrl = sp.get("quick_capture_url");
    const qTitle = sp.get("quick_capture_title");
    if (qUrl || qTitle) {
      if (qUrl) setQcUrl(qUrl);
      if (qTitle) setQcTitle(qTitle);
      setQuickCaptureOpen(true);
    }
  }

  const query = useMemo(() => {
    const params = new URLSearchParams();
    if (search) params.set("search", search);
    if (status) params.set("status", status);
    if (verifiedOnly) params.set("verified_only", "true");
    if (country) params.set("country", country);
    if (category) params.set("category", category);
    if (faculty) params.set("faculty", faculty);
    if (axis) params.set("axis", axis);
    if (sector) params.set("sector", sector);
    if (closingWindow) params.set("closing_within_days", closingWindow);
    if (onlyAmount) params.set("only_with_amount", "true");
    if (onlyFavorites) params.set("only_favorites", "true");
    if (sortBy) params.set("sort_by", sortBy);
    if (closeDateFrom) params.set("close_date_from", closeDateFrom);
    if (closeDateTo) params.set("close_date_to", closeDateTo);
    if (minAmount) params.set("min_amount", minAmount);
    if (maxAmount) params.set("max_amount", maxAmount);
    params.set("page", String(page));
    params.set("page_size", String(pageSize));
    return params.toString() ? `?${params.toString()}` : "";
  }, [search, status, country, category, faculty, axis, sector, closingWindow, onlyAmount, onlyFavorites, sortBy, closeDateFrom, closeDateTo, minAmount, maxAmount, page, verifiedOnly]);

  const opportunities = useQuery({
    queryKey: ["opportunities", query],
    queryFn: () => api.opportunities(query),
    enabled: !(semanticMode && search.trim().length >= 2),
  });
  const semanticResults = useQuery({
    queryKey: ["opportunities-semantic", search],
    queryFn: () => api.semanticSearch(search.trim(), 20),
    enabled: semanticMode && search.trim().length >= 2,
  });

  const compareMutation = useMutation({
    mutationFn: () => api.compareOpportunities(Array.from(selected).slice(0, 4)),
    onSuccess: (res) => setCompareItems(res),
    onError: (err) => toast.error(err instanceof Error ? err.message : "Error comparando convocatorias"),
  });

  const quickCaptureMutation = useMutation({
    mutationFn: () =>
      api.quickCaptureOpportunity({
        url: qcUrl.trim() || undefined,
        title: qcTitle.trim() || undefined,
        entity: qcEntity.trim() || undefined,
        raw_text: qcText.trim() || undefined,
      }),
    onSuccess: (created) => {
      toast.success(`Convocatoria capturada: ${created.title}`);
      setQuickCaptureOpen(false);
      setQcUrl("");
      setQcTitle("");
      setQcEntity("");
      setQcText("");
      queryClient.invalidateQueries({ queryKey: ["opportunities"] });
      void invalidateDashboardQueries(queryClient);
    },
    onError: (err) => toast.error(err instanceof Error ? err.message : "No se pudo capturar la convocatoria"),
  });

  const favorite = useMutation({
    mutationFn: api.favorite,
    onSuccess: () => { toast.success("Guardada"); queryClient.invalidateQueries({ queryKey: ["opportunities"] }); },
  });

  const setStatusBatch = useMutation({
    mutationFn: async (status: string) => {
      const results = await Promise.allSettled(
        Array.from(selected).map((id) => api.setOpportunityStatus(id, status))
      );
      return { total: selected.size, done: results.filter((r) => r.status === "fulfilled").length };
    },
    onSuccess: (r) => {
      toast.success(`${r.done} de ${r.total} actualizadas`);
      setSelected(new Set());
      queryClient.invalidateQueries({ queryKey: ["opportunities"] });
      void invalidateDashboardQueries(queryClient);
    },
    onError: () => toast.error("Error al actualizar"),
  });

  const exportSelected = useMutation({
    mutationFn: async () => {
      const csvHeader = "title,entity,country,status,close_date,funding_amount,official_url\n";
      const rows = items.filter((i) => selected.has(i.id)).map((i) =>
        `"${i.title.replace(/"/g, '""')}","${i.entity.replace(/"/g, '""')}","${i.country.replace(/"/g, '""')}","${i.status}",${i.close_date ?? ""},${i.funding_amount_raw ?? ""},"${(i.official_url ?? "").replace(/"/g, '""')}"`
      ).join("\n");
      const blob = new Blob([csvHeader + rows], { type: "text/csv" });
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url; a.download = "convocatorias-seleccionadas.csv";
      a.click(); window.URL.revokeObjectURL(url);
    },
  });

  const similarityById = useMemo(() => {
    const m = new Map<string, number>();
    for (const s of semanticResults.data?.items ?? []) {
      m.set(s.opportunity.id, s.similarity);
    }
    return m;
  }, [semanticResults.data?.items]);

  // eslint-disable-next-line react-hooks/preserve-manual-memoization
  const items = useMemo(() => {
    if (semanticMode && search.trim().length >= 2) {
      return (semanticResults.data?.items ?? []).map((x) => x.opportunity);
    }
    const raw = opportunities.data?.items ?? [];
    return sortBy ? raw : sortItems(raw);
  }, [semanticMode, search, semanticResults.data?.items, opportunities.data?.items, sortBy]);
  const total = semanticMode && search.trim().length >= 2 ? items.length : (opportunities.data?.total ?? 0);
  const totalPages = semanticMode && search.trim().length >= 2 ? 1 : Math.max(Math.ceil(total / pageSize), 1);

  return (
    <section className="space-y-6">
      <div className="flex flex-col gap-3 lg:flex-row lg:items-end lg:justify-between">
        <div>
          <h1 className="text-3xl font-semibold tracking-tight text-slate-950 dark:text-white">Convocatorias</h1>
          <p className="mt-2 max-w-2xl text-sm text-slate-600 dark:text-slate-400">
            {total} oportunidades detectadas {semanticMode && search.trim().length >= 2 ? "· Modo búsqueda semántica IA" : ""}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button
            variant="default"
            size="sm"
            onClick={() => setQuickCaptureOpen(true)}
          >
            <Plus className="h-4 w-4" /> Captura rápida
          </Button>
          <Button
            variant={semanticMode ? "default" : "outline"}
            size="sm"
            onClick={() => setSemanticMode((v) => !v)}
          >
            <Sparkles className="h-4 w-4" />
            {semanticMode ? "Búsqueda semántica activa" : "Activar búsqueda semántica IA"}
          </Button>
          <Button
            variant="outline"
            size="sm"
            onClick={() => downloadFromApi(`/opportunities/calendar.ics${country ? `?country=${encodeURIComponent(country)}` : ""}`, "convocaradar-cierres.ics")}
          >
            <Calendar className="h-4 w-4" /> Exportar .ics
          </Button>
        </div>
      </div>

      <Card>
        <CardContent className="grid gap-3 p-4 sm:grid-cols-2 xl:grid-cols-5">
          <Select value={status} onChange={(e) => { setStatus(e.target.value); setPage(1); }}>
            {statuses.map((s) => (<option key={s.value} value={s.value}>{s.label}</option>))}
          </Select>
          <Input placeholder="Buscar..." value={search} onChange={(e) => { setSearch(e.target.value); setPage(1); }} />
          <Input placeholder="País" value={country} onChange={(e) => { setCountry(e.target.value); setPage(1); }} />
          <Select value={faculty} onChange={(e) => { setFaculty(e.target.value); setPage(1); }}>
            <option value="">Todas las facultades</option>
            <option value="F1">F1 Administración</option>
            <option value="F2">F2 Arq. e Ing.</option>
            <option value="F3">F3 Salud</option>
            <option value="F4">F4 Sociales</option>
          </Select>
          <label className="flex items-center gap-2 rounded-md border border-slate-200 px-3 py-2 text-sm text-slate-700 dark:border-slate-700 dark:text-slate-200">
            <input
              type="checkbox"
              className="h-4 w-4 accent-cyan-600"
              checked={verifiedOnly}
              onChange={(e) => { setVerifiedOnly(e.target.checked); setPage(1); }}
            />
            Solo verificadas
          </label>
          <Select value={axis} onChange={(e) => { setAxis(e.target.value); setPage(1); }}>
            <option value="">Todos los ejes</option>
            <option value="docencia">Docencia</option>
            <option value="investigacion">Investigación</option>
            <option value="extension">Extensión</option>
            <option value="internacionalizacion">Internacionalización</option>
            <option value="bienestar">Bienestar</option>
            <option value="innovacion">Innovación</option>
          </Select>
        </CardContent>
        <CardContent className="flex flex-wrap gap-3 border-t border-slate-200 p-4 dark:border-slate-700">
          <Input placeholder="Categoría" value={category} onChange={(e) => { setCategory(e.target.value); setPage(1); }} className="max-w-xs" />
          <Select className="max-w-[180px]" value={closingWindow} onChange={(e) => { setClosingWindow(e.target.value); setPage(1); }}>
            <option value="">Cualquier cierre</option>
            <option value="7">Cierre ≤ 7 días</option>
            <option value="15">Cierre ≤ 15 días</option>
            <option value="30">Cierre ≤ 30 días</option>
            <option value="60">Cierre ≤ 60 días</option>
          </Select>
          <Select className="max-w-[180px]" value={sortBy} onChange={(e) => { setSortBy(e.target.value); setPage(1); }}>
            <option value="">Orden: cierre próximo</option>
            <option value="amount_desc">Mayor monto</option>
            <option value="close_desc">Cierre más lejano</option>
            <option value="title_asc">Título A–Z</option>
            <option value="recent">Más recientes</option>
          </Select>
          <label className="flex items-center gap-2 rounded-md border border-slate-200 px-3 py-2 text-sm dark:border-slate-700">
            <input type="checkbox" className="h-4 w-4 accent-cyan-600" checked={onlyAmount} onChange={(e) => { setOnlyAmount(e.target.checked); setPage(1); }} />
            Con monto
          </label>
          <label className="flex items-center gap-2 rounded-md border border-slate-200 px-3 py-2 text-sm dark:border-slate-700">
            <input type="checkbox" className="h-4 w-4 accent-cyan-600" checked={onlyFavorites} onChange={(e) => { setOnlyFavorites(e.target.checked); setPage(1); }} />
            Favoritas
          </label>
          <Button variant="outline" onClick={() => setShowAdvanced(!showAdvanced)}>
            {showAdvanced ? <ChevronUp className="h-4 w-4" /> : <ChevronDown className="h-4 w-4" />}
            Filtros avanzados
          </Button>
        </CardContent>
        {showAdvanced && (
          <CardContent className="grid gap-3 border-t border-slate-200 p-4 sm:grid-cols-2 xl:grid-cols-5 dark:border-slate-700">
            <div>
              <label className="text-xs text-slate-500 dark:text-slate-400">Sector</label>
              <Input placeholder="Ej: ciencia, salud, turismo" value={sector} onChange={(e) => { setSector(e.target.value); setPage(1); }} />
            </div>
            <div>
              <label className="text-xs text-slate-500 dark:text-slate-400">Cierre desde</label>
              <Input type="date" value={closeDateFrom} onChange={(e) => { setCloseDateFrom(e.target.value); setPage(1); }} />
            </div>
            <div>
              <label className="text-xs text-slate-500 dark:text-slate-400">Cierre hasta</label>
              <Input type="date" value={closeDateTo} onChange={(e) => { setCloseDateTo(e.target.value); setPage(1); }} />
            </div>
            <div>
              <label className="text-xs text-slate-500 dark:text-slate-400">Monto mínimo (USD)</label>
              <Input type="number" placeholder="Ej: 50000" value={minAmount} onChange={(e) => { setMinAmount(e.target.value); setPage(1); }} />
            </div>
            <div>
              <label className="text-xs text-slate-500 dark:text-slate-400">Monto máximo (USD)</label>
              <Input type="number" placeholder="Ej: 500000" value={maxAmount} onChange={(e) => { setMaxAmount(e.target.value); setPage(1); }} />
            </div>
          </CardContent>
        )}
      </Card>

      {/* Batch actions bar */}
      {selected.size > 0 && (
        <Card className="border-cyan-500/30 bg-cyan-50/50 dark:bg-cyan-400/5 dark:border-cyan-400/20">
          <CardContent className="flex flex-wrap items-center gap-3 p-3">
            <span className="text-sm font-medium text-cyan-800 dark:text-cyan-200">{selected.size} seleccionadas</span>
            <Button size="sm" variant="outline" onClick={() => setStatusBatch.mutate("review")}>
              <Eye className="h-3.5 w-3.5" /> Marcar revisadas
            </Button>
            <Button size="sm" variant="outline" onClick={() => exportSelected.mutate()}>
              <Download className="h-3.5 w-3.5" /> Exportar selección
            </Button>
            {selected.size >= 2 && selected.size <= 4 && (
              <Button size="sm" onClick={() => compareMutation.mutate()} disabled={compareMutation.isPending}>
                <Columns className="h-3.5 w-3.5" /> Comparar ({selected.size})
              </Button>
            )}
            <Button size="sm" variant="outline" onClick={() => setSelected(new Set())}>
              <Trash2 className="h-3.5 w-3.5" /> Limpiar
            </Button>
          </CardContent>
        </Card>
      )}

      {(opportunities.isLoading || (semanticMode && semanticResults.isLoading)) ? <LoadingState label="Cargando" /> : null}
      {(opportunities.error || semanticResults.error) ? <ErrorState message={(opportunities.error ?? semanticResults.error)?.message ?? "Error"} /> : null}
      {(opportunities.data || semanticResults.data) && items.length === 0 ? (
        <EmptyState title="Sin resultados" detail="Probá con otros filtros." />
      ) : null}

      {(opportunities.data || semanticResults.data) && items.length > 0 ? (
        <Card>
          <CardContent className="space-y-4 overflow-x-auto p-0">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="w-10">
                    <input
                      type="checkbox"
                      className="h-4 w-4 accent-cyan-600"
                      checked={items.length > 0 && selected.size === items.length}
                      onChange={(e) => setSelected(e.target.checked ? new Set(items.map((i) => i.id)) : new Set())}
                    />
                  </TableHead>
                  <TableHead>Título</TableHead>
                  <TableHead>País</TableHead>
                  <TableHead>Categoría</TableHead>
                  <TableHead>Cierre</TableHead>
                  <TableHead>Monto</TableHead>
                  <TableHead>Estado</TableHead>
                  <TableHead>Acciones</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {items.map((item) => {
                  const displayStatus = liveOpportunityStatus(item.status, item.close_date);
                  return (
                  <TableRow key={item.id} className={selected.has(item.id) ? "bg-cyan-50/50 dark:bg-cyan-400/5" : ""}>
                    <TableCell>
                      <input
                        type="checkbox"
                        className="h-4 w-4 accent-cyan-600"
                        checked={selected.has(item.id)}
                        onChange={() => {
                          const next = new Set(selected);
                          next.has(item.id) ? next.delete(item.id) : next.add(item.id);
                          setSelected(next);
                        }}
                      />
                    </TableCell>
                    <TableCell className="min-w-64 max-w-[20rem] font-medium text-slate-950 dark:text-white">
                      <Link href={`/opportunities/${item.id}`} className="hover:underline">
                        <span className="line-clamp-2">{decodeVisibleText(item.title, "Sin título")}</span>
                      </Link>
                      <p className="mt-1 line-clamp-2 text-xs text-slate-500 dark:text-slate-400">{cleanSummary(item.summary)}</p>
                    </TableCell>
                    <TableCell>{decodeVisibleText(item.country, "—")}</TableCell>
                    <TableCell className="max-w-32">
                      <span className="truncate block">{item.categories.slice(0, 2).join(", ") || "—"}</span>
                    </TableCell>
                    <TableCell>{item.close_date ? new Date(item.close_date).toLocaleDateString("es-CO") : "Sin fecha"}</TableCell>
                    <TableCell>{formatAmount(item.funding_amount_raw)}</TableCell>
                    <TableCell>
                      <div className="flex flex-wrap items-center gap-1">
                        <Badge tone={displayStatus}>{translateOpportunityStatus(displayStatus)}</Badge>
                        {similarityById.has(item.id) && (
                          <Badge tone="high">
                            Similitud {Math.round((similarityById.get(item.id) ?? 0) * 100)}%
                          </Badge>
                        )}
                        {!item.close_date || (item.confidence_score ?? 1) <= 0.3 ? (
                          <Badge tone="unknown">Sin verificar</Badge>
                        ) : null}
                      </div>
                    </TableCell>
                    <TableCell>
                      <div className="flex gap-2">
                        <Button variant="outline" size="icon" title="Favorita" onClick={() => favorite.mutate(item.id)}>
                          <Star className="h-4 w-4" />
                        </Button>
                        <Link href={`/opportunities/${item.id}`} className={actionLinkClass} aria-label="Ver">
                          <Eye className="h-4 w-4" />
                        </Link>
                      </div>
                    </TableCell>
                  </TableRow>
                  );
                })}
              </TableBody>
            </Table>
            <div className="flex items-center justify-between gap-3 px-4 pb-4 pt-2">
              <Button variant="outline" disabled={page <= 1} onClick={() => setPage(page - 1)}>
                <ChevronLeft className="h-4 w-4" /> Anterior
              </Button>
              <span className="text-sm text-slate-500">Pág. {page} de {totalPages} ({total} total)</span>
              <Button variant="outline" disabled={page >= totalPages} onClick={() => setPage(page + 1)}>
                Siguiente <ChevronRight className="h-4 w-4" />
              </Button>
            </div>
          </CardContent>
        </Card>
      ) : null}

      {compareItems && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4">
          <Card className="max-h-[88vh] w-full max-w-5xl overflow-y-auto">
            <CardHeader className="flex flex-row items-center justify-between border-b border-slate-200 dark:border-slate-700">
              <CardTitle className="flex items-center gap-2 text-lg">
                <Columns className="h-5 w-5" /> Comparador lado a lado ({compareItems.length})
              </CardTitle>
              <Button variant="ghost" size="icon" onClick={() => setCompareItems(null)}>
                <X className="h-4 w-4" />
              </Button>
            </CardHeader>
            <CardContent className="pt-4 overflow-x-auto">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead className="w-36">Criterio</TableHead>
                    {compareItems.map((c) => (
                      <TableHead key={c.opportunity.id} className="min-w-52">
                        <Link href={`/opportunities/${c.opportunity.id}`} className="underline">
                          {decodeVisibleText(c.opportunity.title, "Sin título")}
                        </Link>
                      </TableHead>
                    ))}
                  </TableRow>
                </TableHeader>
                <TableBody>
                  <TableRow>
                    <TableCell className="font-medium">Entidad / País</TableCell>
                    {compareItems.map((c) => (
                      <TableCell key={c.opportunity.id}>{c.opportunity.entity} · {c.opportunity.country}</TableCell>
                    ))}
                  </TableRow>
                  <TableRow>
                    <TableCell className="font-medium">Cierre</TableCell>
                    {compareItems.map((c) => (
                      <TableCell key={c.opportunity.id}>
                        {c.opportunity.close_date ? c.opportunity.close_date.slice(0, 10) : "Sin fecha"}
                      </TableCell>
                    ))}
                  </TableRow>
                  <TableRow>
                    <TableCell className="font-medium">Monto</TableCell>
                    {compareItems.map((c) => (
                      <TableCell key={c.opportunity.id}>{formatAmount(c.opportunity.funding_amount_raw)}</TableCell>
                    ))}
                  </TableRow>
                  <TableRow>
                    <TableCell className="font-medium">Puntaje perfil</TableCell>
                    {compareItems.map((c) => (
                      <TableCell key={c.opportunity.id}>
                        {c.latest_score ? `${Math.round(c.latest_score.score)}/100 (${c.latest_score.priority})` : "Sin calcular"}
                      </TableCell>
                    ))}
                  </TableRow>
                  <TableRow>
                    <TableCell className="font-medium">Facultades afines</TableCell>
                    {compareItems.map((c) => (
                      <TableCell key={c.opportunity.id} className="text-xs">
                        {c.matches.slice(0, 3).map((m) => `${m.faculty_name} (${Math.round(m.final_score * 100)}%)`).join(", ") || "Sin matches aún"}
                      </TableCell>
                    ))}
                  </TableRow>
                  <TableRow>
                    <TableCell className="font-medium">Elegibilidad / Requisitos</TableCell>
                    {compareItems.map((c) => (
                      <TableCell key={c.opportunity.id} className="text-xs">
                        {(c.opportunity.eligible_applicants ?? []).slice(0, 2).join(" · ") || (c.opportunity.requirements ?? []).slice(0, 2).join(" · ") || "Por validar"}
                      </TableCell>
                    ))}
                  </TableRow>
                </TableBody>
              </Table>
            </CardContent>
          </Card>
        </div>
      )}

      {quickCaptureOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4">
          <Card className="w-full max-w-xl">
            <CardHeader className="flex flex-row items-center justify-between border-b border-slate-200 dark:border-slate-700">
              <CardTitle>Captura rápida de convocatoria externa</CardTitle>
              <Button variant="ghost" size="icon" onClick={() => setQuickCaptureOpen(false)}>
                <X className="h-4 w-4" />
              </Button>
            </CardHeader>
            <CardContent className="pt-4">
              <form
                className="space-y-3"
                onSubmit={(e) => {
                  e.preventDefault();
                  quickCaptureMutation.mutate();
                }}
              >
                <Input
                  placeholder="URL pública de la convocatoria (https://...)"
                  value={qcUrl}
                  onChange={(e) => setQcUrl(e.target.value)}
                />
                <div className="grid gap-2 sm:grid-cols-2">
                  <Input
                    placeholder="Título (opcional)"
                    value={qcTitle}
                    onChange={(e) => setQcTitle(e.target.value)}
                  />
                  <Input
                    placeholder="Entidad financiadora (opcional)"
                    value={qcEntity}
                    onChange={(e) => setQcEntity(e.target.value)}
                  />
                </div>
                <textarea
                  className="min-h-28 w-full rounded-md border border-slate-300 bg-white p-3 text-sm dark:border-slate-700 dark:bg-slate-900"
                  placeholder="O pegá acá el texto/resumen/bases de la convocatoria..."
                  value={qcText}
                  onChange={(e) => setQcText(e.target.value)}
                />
                <div className="rounded-lg border border-dashed border-slate-300 bg-slate-50 p-2.5 text-xs dark:border-slate-700 dark:bg-slate-900/50">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-medium text-slate-600 dark:text-slate-300">
                      Bookmarklet de 1 clic (guardá desde cualquier portal en tu barra de marcadores)
                    </span>
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      onClick={() => {
                        const base = typeof window !== "undefined" ? `${window.location.origin}${window.location.pathname}` : "";
                        const snippet = `javascript:(function(){window.open('${base}?quick_capture_url='+encodeURIComponent(location.href)+'&quick_capture_title='+encodeURIComponent(document.title),'_blank');})();`;
                        if (typeof navigator !== "undefined" && navigator.clipboard) {
                          void navigator.clipboard.writeText(snippet);
                          toast.success("Código bookmarklet copiado al portapapeles");
                        }
                      }}
                    >
                      Copiar bookmarklet
                    </Button>
                  </div>
                </div>
                <div className="flex justify-end gap-2">
                  <Button type="button" variant="outline" onClick={() => setQuickCaptureOpen(false)}>
                    Cancelar
                  </Button>
                  <Button
                    type="submit"
                    disabled={quickCaptureMutation.isPending || (!qcUrl.trim() && !qcText.trim())}
                  >
                    {quickCaptureMutation.isPending ? "Analizando y guardando..." : "Capturar e indexar"}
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
