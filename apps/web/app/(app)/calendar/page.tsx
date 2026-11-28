"use client";

import { useQuery } from "@tanstack/react-query";
import { CalendarDays, ChevronLeft, ChevronRight, Download, ExternalLink } from "lucide-react";
import Link from "next/link";
import { useMemo, useState } from "react";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import { api, downloadFromApi } from "@/lib/api";

function toMonthKey(d: Date) {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
}

function shiftMonth(monthKey: string, delta: number) {
  const [y, m] = monthKey.split("-").map(Number);
  const next = new Date(y, (m - 1) + delta, 1);
  return toMonthKey(next);
}

const urgencyVariant: Record<string, "danger" | "warning" | "secondary" | "default"> = {
  critical: "danger",
  soon: "warning",
  upcoming: "default",
  closed: "secondary",
};

const urgencyLabel: Record<string, string> = {
  critical: "Cierre ≤ 7 días",
  soon: "Cierre ≤ 15 días",
  upcoming: "Próxima",
  closed: "Cerrada",
};

export default function CalendarPage() {
  const [month, setMonth] = useState(() => toMonthKey(new Date()));
  const eventsQuery = useQuery({
    queryKey: ["calendar-events", month],
    queryFn: () => api.calendarEvents(month),
  });

  const groupedByDay = useMemo(() => {
    const map = new Map<string, NonNullable<typeof eventsQuery.data>>();
    for (const ev of eventsQuery.data ?? []) {
      const day = ev.close_date.slice(0, 10);
      const list = map.get(day) ?? [];
      list.push(ev);
      map.set(day, list);
    }
    return Array.from(map.entries()).sort(([a], [b]) => a.localeCompare(b));
  }, [eventsQuery.data]);

  async function handleExportIcs() {
    try {
      await downloadFromApi("/opportunities/calendar.ics", `convocaradar-${month}.ics`);
      toast.success("Calendario .ics descargado");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "No se pudo descargar el .ics");
    }
  }

  return (
    <section className="space-y-6">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <p className="text-xs uppercase tracking-[0.2em] text-[#005652] dark:text-[#8ce5e2]">
            Agenda de cierres
          </p>
          <h1 className="text-2xl font-bold flex items-center gap-2">
            <CalendarDays className="h-6 w-6 text-[#005652]" /> Calendario de convocatorias
          </h1>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button variant="outline" size="sm" onClick={() => setMonth((m) => shiftMonth(m, -1))}>
            <ChevronLeft className="h-4 w-4" /> Mes anterior
          </Button>
          <span className="min-w-[90px] text-center text-sm font-semibold">{month}</span>
          <Button variant="outline" size="sm" onClick={() => setMonth((m) => shiftMonth(m, 1))}>
            Mes siguiente <ChevronRight className="h-4 w-4" />
          </Button>
          <Button size="sm" onClick={handleExportIcs}>
            <Download className="h-4 w-4" /> Exportar .ics
          </Button>
        </div>
      </div>

      {eventsQuery.isLoading ? (
        <LoadingState label="Cargando agenda de cierres" />
      ) : eventsQuery.isError ? (
        <ErrorState
          message={eventsQuery.error instanceof Error ? eventsQuery.error.message : "Error cargando calendario"}
        />
      ) : groupedByDay.length === 0 ? (
        <EmptyState
          title={`Sin cierres registrados en ${month}`}
          detail="Cambiá de mes o revisá las convocatorias sin fecha confirmada."
        />
      ) : (
        <div className="space-y-4">
          {groupedByDay.map(([day, items]) => (
            <Card key={day}>
              <CardHeader className="pb-2">
                <CardTitle className="text-base flex items-center justify-between">
                  <span>{day}</span>
                  <Badge tone="medium">{items.length} cierre(s)</Badge>
                </CardTitle>
              </CardHeader>
              <CardContent className="grid gap-3 md:grid-cols-2">
                {items.map((ev) => (
                  <div
                    key={ev.opportunity_id}
                    className="flex flex-col justify-between gap-2 rounded-lg border border-slate-200 p-3 dark:border-slate-800"
                  >
                    <div>
                      <div className="flex flex-wrap items-center gap-2">
                        <Badge tone={ev.urgency === "critical" ? "closing_soon" : ev.urgency === "closed" ? "closed" : "open"}>
                          {urgencyLabel[ev.urgency] ?? ev.urgency}
                        </Badge>
                        <span className="text-xs text-slate-500">
                          {ev.days_to_close >= 0 ? `Faltan ${ev.days_to_close} días` : "Vencida"}
                        </span>
                      </div>
                      <Link
                        href={`/opportunities/${ev.opportunity_id}`}
                        className="mt-2 block text-sm font-semibold hover:text-[#005652]"
                      >
                        {ev.title}
                      </Link>
                      <p className="text-xs text-slate-500">
                        {ev.entity} · {ev.country} · {ev.funding_amount_raw || "Monto por validar"}
                      </p>
                    </div>
                    <div className="flex items-center gap-2 pt-1">
                      <Link href={`/opportunities/${ev.opportunity_id}`}>
                        <Button variant="outline" size="sm">
                          Abrir ficha
                        </Button>
                      </Link>
                      {ev.official_url && (
                        <a href={ev.official_url} target="_blank" rel="noreferrer">
                          <Button variant="ghost" size="sm">
                            <ExternalLink className="h-3.5 w-3.5" /> Portal
                          </Button>
                        </a>
                      )}
                    </div>
                  </div>
                ))}
              </CardContent>
            </Card>
          ))}
        </div>
      )}
    </section>
  );
}
