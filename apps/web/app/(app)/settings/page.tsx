"use client";

import { Database, LockKeyhole, Mail, PlugZap, ShieldCheck, Building2, MapPin, Globe, Tags, Coins, Users, Briefcase, KeyRound, Save } from "lucide-react";
import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { ErrorState, LoadingState } from "@/components/ui/state";
import { API_URL, api } from "@/lib/api";
import { ProfileEditor } from "@/components/faculty/ProfileEditor";
import type { Organization, OrganizationProfile } from "@/lib/types";

function OrgInfo({ org, profile }: { org: Organization; profile: OrganizationProfile }) {
  const infoItems = [
    { icon: Building2, label: "Organización", value: org.name },
    { icon: MapPin, label: "País", value: org.country || profile.country },
    { icon: Globe, label: "Sitio web", value: org.website || "—" },
    { icon: Tags, label: "Tipo", value: profile.organization_type || org.type },
    { icon: Users, label: "Áreas de interés", value: profile.areas_of_interest?.join(", ") || "—" },
    { icon: Coins, label: "Tipos de financiamiento", value: profile.funding_types?.join(", ") || "—" },
    { icon: Briefcase, label: "Capacidad de aplicación", value: profile.application_capacity || "—" },
  ];

  return (
    <Card>
      <CardHeader className="border-b border-slate-200 pb-4 dark:border-slate-700">
        <CardTitle className="flex items-center gap-2 text-slate-950 dark:text-white">
          <Building2 className="h-4 w-4" />
          Organización
        </CardTitle>
      </CardHeader>
      <CardContent className="grid gap-4 pt-5 sm:grid-cols-2 xl:grid-cols-3">
        {infoItems.map((item) => {
          const Icon = item.icon;
          return (
            <div key={item.label} className="flex items-start gap-3 rounded-md border border-slate-200 bg-white p-3 dark:border-slate-800 dark:bg-slate-900">
              <Icon className="mt-0.5 h-4 w-4 shrink-0 text-slate-500" />
              <div className="min-w-0">
                <p className="text-xs uppercase tracking-[0.18em] text-slate-500 dark:text-slate-400">{item.label}</p>
                <p className="mt-1 text-sm font-medium text-slate-900 dark:text-white truncate">{item.value}</p>
              </div>
            </div>
          );
        })}
      </CardContent>
    </Card>
  );
}

const OPERATIONAL_CARDS = [
  { icon: Database, title: "API", value: API_URL },
  { icon: LockKeyhole, title: "Seguridad", value: "JWT, permisos por organización y protección SSRF" },
  { icon: Mail, title: "Alertas", value: "SMTP configurable; la ejecución local registra alertas sin correo real" },
  { icon: PlugZap, title: "Scraping", value: "Motor híbrido con conectores dedicados, reintentos y health checks" },
  { icon: ShieldCheck, title: "Auditoría", value: "Acciones sensibles registradas en logs y eventos administrativos" },
];

export default function SettingsPage() {
  const qc = useQueryClient();
  const org = useQuery<Organization>({
    queryKey: ["organization"],
    queryFn: () => api.organization() as Promise<Organization>,
  });

  const profile = useQuery<OrganizationProfile>({
    queryKey: ["profile"],
    queryFn: () => api.profile() as Promise<OrganizationProfile>,
  });

  const [orgName, setOrgName] = useState("");
  const [orgCountry, setOrgCountry] = useState("");
  const [orgWebsite, setOrgWebsite] = useState("");
  const [areasText, setAreasText] = useState("");
  const [fundingText, setFundingText] = useState("");
  const [capacity, setCapacity] = useState("medium");
  const [currentPw, setCurrentPw] = useState("");
  const [newPw, setNewPw] = useState("");

  // The edit form is user-editable but seeded from the server payload, so the
  // seed is applied during render by comparing against the last seeded value
  // (React's "storing information from previous renders" pattern) instead of
  // from an effect. A refetch that replaces the query data reseeds the form.
  const [orgSeed, setOrgSeed] = useState<Organization | null>(null);
  if (org.data && org.data !== orgSeed) {
    setOrgSeed(org.data);
    setOrgName(org.data.name || "");
    setOrgCountry(org.data.country || "Colombia");
    setOrgWebsite(org.data.website || "");
  }

  const [profileSeed, setProfileSeed] = useState<OrganizationProfile | null>(null);
  if (profile.data && profile.data !== profileSeed) {
    setProfileSeed(profile.data);
    setAreasText((profile.data.areas_of_interest || []).join(", "));
    setFundingText((profile.data.funding_types || []).join(", "));
    setCapacity(profile.data.application_capacity || "medium");
  }

  const saveOrg = useMutation({
    mutationFn: async (e: FormEvent) => {
      e.preventDefault();
      await api.updateOrganization({
        name: orgName.trim(),
        country: orgCountry.trim() || "Colombia",
        website: orgWebsite.trim() || null,
      });
      await api.updateProfile({
        ...(profile.data ?? {}),
        country: orgCountry.trim() || "Colombia",
        areas_of_interest: areasText.split(",").map((s) => s.trim()).filter(Boolean),
        funding_types: fundingText.split(",").map((s) => s.trim()).filter(Boolean),
        application_capacity: capacity,
      });
    },
    onSuccess: () => {
      toast.success("Organización y perfil actualizados");
      void qc.invalidateQueries({ queryKey: ["organization"] });
      void qc.invalidateQueries({ queryKey: ["profile"] });
    },
    onError: (err) => toast.error(err instanceof Error ? err.message : "No se pudo guardar"),
  });

  const changePw = useMutation({
    mutationFn: (e: FormEvent) => {
      e.preventDefault();
      return api.changePassword(currentPw, newPw);
    },
    onSuccess: () => {
      toast.success("Contraseña actualizada correctamente");
      setCurrentPw("");
      setNewPw("");
    },
    onError: (err) => toast.error(err instanceof Error ? err.message : "No se pudo cambiar la contraseña"),
  });

  if (org.isLoading || profile.isLoading) return <LoadingState label="Cargando configuración" />;
  if (org.error) return <ErrorState message={org.error.message} />;

  return (
    <section className="space-y-6">
      <div>
        <h1 className="text-3xl font-semibold tracking-tight text-slate-950 dark:text-white">Configuración</h1>
        <p className="mt-2 max-w-2xl text-sm text-slate-600 dark:text-slate-400">
          Datos de la organización, seguridad de cuenta y configuración operativa del sistema.
        </p>
      </div>

      {org.data && profile.data && <OrgInfo org={org.data} profile={profile.data} />}

      <div className="grid gap-6 lg:grid-cols-2">
        <Card>
          <CardHeader className="border-b border-slate-200 dark:border-slate-700 pb-4">
            <CardTitle className="flex items-center gap-2 text-base">
              <Save className="h-4 w-4 text-[#005652]" /> Editar organización y perfil de matching
            </CardTitle>
            <CardDescription>Ajusta áreas estratégicas y capacidad para recalcular afinidades.</CardDescription>
          </CardHeader>
          <CardContent className="pt-4">
            <form className="space-y-3" onSubmit={(e) => saveOrg.mutate(e)}>
              <Input placeholder="Nombre de la organización" value={orgName} onChange={(e) => setOrgName(e.target.value)} required />
              <div className="grid grid-cols-2 gap-2">
                <Input placeholder="País" value={orgCountry} onChange={(e) => setOrgCountry(e.target.value)} />
                <Select value={capacity} onChange={(e) => setCapacity(e.target.value)}>
                  <option value="low">Capacidad baja</option>
                  <option value="medium">Capacidad media</option>
                  <option value="high">Capacidad alta</option>
                </Select>
              </div>
              <Input placeholder="Sitio web institucional (https://...)" value={orgWebsite} onChange={(e) => setOrgWebsite(e.target.value)} />
              <Input placeholder="Áreas de interés (separadas por coma)" value={areasText} onChange={(e) => setAreasText(e.target.value)} />
              <Input placeholder="Tipos de financiamiento (grant, cofinancing...)" value={fundingText} onChange={(e) => setFundingText(e.target.value)} />
              <Button type="submit" disabled={saveOrg.isPending}>
                <Save className="h-4 w-4" />
                {saveOrg.isPending ? "Guardando..." : "Guardar cambios"}
              </Button>
            </form>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="border-b border-slate-200 dark:border-slate-700 pb-4">
            <CardTitle className="flex items-center gap-2 text-base">
              <KeyRound className="h-4 w-4 text-[#005652]" /> Cambiar contraseña
            </CardTitle>
            <CardDescription>Actualiza tu clave de acceso personal (mínimo 10 caracteres).</CardDescription>
          </CardHeader>
          <CardContent className="pt-4">
            <form className="space-y-3" onSubmit={(e) => changePw.mutate(e)}>
              <Input type="password" placeholder="Contraseña actual" value={currentPw} onChange={(e) => setCurrentPw(e.target.value)} required />
              <Input type="password" minLength={10} placeholder="Nueva contraseña (mínimo 10 caracteres)" value={newPw} onChange={(e) => setNewPw(e.target.value)} required />
              <Button type="submit" variant="outline" disabled={changePw.isPending || newPw.length < 10}>
                <KeyRound className="h-4 w-4" />
                {changePw.isPending ? "Actualizando..." : "Actualizar contraseña"}
              </Button>
            </form>
          </CardContent>
        </Card>
      </div>

      <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
        {OPERATIONAL_CARDS.map((item) => {
          const Icon = item.icon;
          return (
            <Card key={item.title}>
              <CardHeader className="border-b border-slate-200 dark:border-slate-700 pb-4">
                <CardTitle className="flex items-center gap-2 text-base text-slate-950 dark:text-white">
                  <Icon className="h-4 w-4" />
                  {item.title}
                </CardTitle>
              </CardHeader>
              <CardContent className="space-y-2 pt-5 text-sm text-slate-700 dark:text-slate-300">
                <p>{item.value}</p>
                <Badge tone="muted">Configuración activa</Badge>
              </CardContent>
            </Card>
          );
        })}
      </div>
      <ProfileEditor />
    </section>
  );
}
