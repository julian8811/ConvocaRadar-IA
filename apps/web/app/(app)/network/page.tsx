"use client";

import { useRef, useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Building2, Download, FlaskConical, Pencil, Plus, Trash2, Upload, Users2, X } from "lucide-react";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/state";
import { api, downloadFromApi, uploadNetworkImport } from "@/lib/api";

type TabKey = "groups" | "partners" | "assets";

export default function NetworkPage() {
  const qc = useQueryClient();
  const [tab, setTab] = useState<TabKey>("groups");
  const importInputRef = useRef<HTMLInputElement | null>(null);

  // Edit IDs
  const [editGroupId, setEditGroupId] = useState<string | null>(null);
  const [editPartnerId, setEditPartnerId] = useState<string | null>(null);
  const [editAssetId, setEditAssetId] = useState<string | null>(null);

  // Group form state
  const [gName, setGName] = useState("");
  const [gFaculty, setGFaculty] = useState("");
  const [gCode, setGCode] = useState("");
  const [gCategory, setGCategory] = useState("A");
  const [gLeader, setGLeader] = useState("");
  const [gEmail, setGEmail] = useState("");
  const [gLines, setGLines] = useState("");
  const [gKeywords, setGKeywords] = useState("");

  // Partner form state
  const [pName, setPName] = useState("");
  const [pType, setPType] = useState("company");
  const [pCountry, setPCountry] = useState("Colombia");
  const [pSector, setPSector] = useState("");
  const [pContact, setPContact] = useState("");
  const [pCapabilities, setPCapabilities] = useState("");
  const [pAgreement, setPAgreement] = useState("active");

  // Institutional asset form state
  const [aType, setAType] = useState("laboratory");
  const [aTitle, setATitle] = useState("");
  const [aFaculty, setAFaculty] = useState("");
  const [aDesc, setADesc] = useState("");
  const [aTags, setATags] = useState("");

  const faculties = useQuery({ queryKey: ["faculties"], queryFn: api.faculties });
  const groups = useQuery({ queryKey: ["research-groups"], queryFn: () => api.researchGroups() });
  const partners = useQuery({ queryKey: ["external-partners"], queryFn: () => api.externalPartners() });
  const assets = useQuery({ queryKey: ["institutional-assets"], queryFn: () => api.institutionalAssets() });

  function resetGroupForm() {
    setEditGroupId(null);
    setGName("");
    setGFaculty("");
    setGCode("");
    setGCategory("A");
    setGLeader("");
    setGEmail("");
    setGLines("");
    setGKeywords("");
  }

  function resetPartnerForm() {
    setEditPartnerId(null);
    setPName("");
    setPType("company");
    setPCountry("Colombia");
    setPSector("");
    setPContact("");
    setPCapabilities("");
    setPAgreement("active");
  }

  function resetAssetForm() {
    setEditAssetId(null);
    setAType("laboratory");
    setATitle("");
    setAFaculty("");
    setADesc("");
    setATags("");
  }

  const saveGroup = useMutation({
    mutationFn: () => {
      const payload = {
        name: gName.trim(),
        faculty_id: gFaculty || null,
        colciencias_code: gCode.trim() || null,
        category: gCategory.trim(),
        leader_name: gLeader.trim(),
        leader_email: gEmail.trim(),
        research_lines: gLines.split(",").map((s) => s.trim()).filter(Boolean),
        keywords: gKeywords.split(",").map((s) => s.trim()).filter(Boolean),
      };
      return editGroupId ? api.updateResearchGroup(editGroupId, payload) : api.createResearchGroup(payload);
    },
    onSuccess: () => {
      toast.success(editGroupId ? "Grupo actualizado" : "Grupo registrado");
      resetGroupForm();
      qc.invalidateQueries({ queryKey: ["research-groups"] });
    },
  });

  const deleteGroup = useMutation({
    mutationFn: (id: string) => api.deleteResearchGroup(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["research-groups"] }),
  });

  const savePartner = useMutation({
    mutationFn: () => {
      const payload = {
        name: pName.trim(),
        partner_type: pType,
        country: pCountry.trim() || "Colombia",
        sector: pSector.trim(),
        contact_name: pContact.trim(),
        capabilities: pCapabilities.split(",").map((s) => s.trim()).filter(Boolean),
        agreement_status: pAgreement,
      };
      return editPartnerId ? api.updateExternalPartner(editPartnerId, payload) : api.createExternalPartner(payload);
    },
    onSuccess: () => {
      toast.success(editPartnerId ? "Aliado actualizado" : "Aliado registrado");
      resetPartnerForm();
      qc.invalidateQueries({ queryKey: ["external-partners"] });
    },
  });

  const deletePartner = useMutation({
    mutationFn: (id: string) => api.deleteExternalPartner(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["external-partners"] }),
  });

  const saveAsset = useMutation({
    mutationFn: () => {
      const payload = {
        asset_type: aType,
        title: aTitle.trim(),
        faculty_id: aFaculty || null,
        description: aDesc.trim(),
        tags: aTags.split(",").map((s) => s.trim()).filter(Boolean),
      };
      return editAssetId ? api.updateInstitutionalAsset(editAssetId, payload) : api.createInstitutionalAsset(payload);
    },
    onSuccess: () => {
      toast.success(editAssetId ? "Activo actualizado" : "Activo guardado en memoria");
      resetAssetForm();
      qc.invalidateQueries({ queryKey: ["institutional-assets"] });
    },
  });

  const deleteAsset = useMutation({
    mutationFn: (id: string) => api.deleteInstitutionalAsset(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["institutional-assets"] }),
  });

  const importMutation = useMutation({
    mutationFn: (file: File) => uploadNetworkImport(tab, file),
    onSuccess: (res) => {
      toast.success(`Importación (${res.entity}): ${res.created} creados, ${res.skipped} omitidos`);
      qc.invalidateQueries({ queryKey: ["research-groups"] });
      qc.invalidateQueries({ queryKey: ["external-partners"] });
      qc.invalidateQueries({ queryKey: ["institutional-assets"] });
    },
    onError: (err) => toast.error(err instanceof Error ? err.message : "No se pudo importar el archivo"),
  });

  function handleGroupSubmit(e: FormEvent) {
    e.preventDefault();
    if (!gName.trim()) return;
    saveGroup.mutate();
  }

  function handlePartnerSubmit(e: FormEvent) {
    e.preventDefault();
    if (!pName.trim()) return;
    savePartner.mutate();
  }

  function handleAssetSubmit(e: FormEvent) {
    e.preventDefault();
    if (!aTitle.trim()) return;
    saveAsset.mutate();
  }

  const facultyList = faculties.data?.faculties ?? [];

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold tracking-tight">Red de Investigación y Memoria Institucional</h1>
          <p className="text-sm text-muted-foreground">
            Catálogo de grupos GrupLAC, aliados externos para consorcios y activos institucionales para el copiloto de propuestas.
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button variant={tab === "groups" ? "default" : "outline"} size="sm" onClick={() => setTab("groups")}>
            <Users2 className="mr-1.5 h-4 w-4" />
            Grupos GrupLAC ({groups.data?.length ?? 0})
          </Button>
          <Button variant={tab === "partners" ? "default" : "outline"} size="sm" onClick={() => setTab("partners")}>
            <Building2 className="mr-1.5 h-4 w-4" />
            Aliados Externos ({partners.data?.length ?? 0})
          </Button>
          <Button variant={tab === "assets" ? "default" : "outline"} size="sm" onClick={() => setTab("assets")}>
            <FlaskConical className="mr-1.5 h-4 w-4" />
            Memoria Institucional ({assets.data?.length ?? 0})
          </Button>
        </div>
      </div>

      <Card>
        <CardContent className="flex flex-wrap items-center justify-between gap-3 py-3 text-xs">
          <span className="text-muted-foreground">
            Carga masiva para la pestaña actual ({tab === "groups" ? "Grupos" : tab === "partners" ? "Aliados" : "Memoria"}): soporta CSV o Excel (.xlsx).
          </span>
          <div className="flex flex-wrap gap-2">
            <Button
              size="sm"
              variant="outline"
              onClick={() => downloadFromApi(`/network/import-template?entity=${tab}`, `plantilla-${tab}.csv`)}
            >
              <Download className="mr-1.5 h-3.5 w-3.5" /> Plantilla CSV
            </Button>
            <input
              ref={importInputRef}
              type="file"
              accept=".csv,.xlsx"
              className="hidden"
              onChange={(e) => {
                const file = e.target.files?.[0];
                if (file) {
                  importMutation.mutate(file);
                  e.target.value = "";
                }
              }}
            />
            <Button
              size="sm"
              disabled={importMutation.isPending}
              onClick={() => importInputRef.current?.click()}
            >
              <Upload className="mr-1.5 h-3.5 w-3.5" />
              {importMutation.isPending ? "Importando..." : "Importar CSV / Excel"}
            </Button>
          </div>
        </CardContent>
      </Card>

      {tab === "groups" && (
        <div className="grid gap-6 lg:grid-cols-[360px_1fr]">
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center justify-between text-base">
                <span>{editGroupId ? "Editar grupo de investigación" : "Registrar grupo de investigación"}</span>
                {editGroupId && (
                  <Button variant="ghost" size="icon" onClick={resetGroupForm}>
                    <X className="h-4 w-4" />
                  </Button>
                )}
              </CardTitle>
              <CardDescription>Datos base de GrupLAC para matching automático con convocatorias.</CardDescription>
            </CardHeader>
            <CardContent>
              <form className="space-y-3" onSubmit={handleGroupSubmit}>
                <Input placeholder="Nombre del grupo *" value={gName} onChange={(e) => setGName(e.target.value)} required />
                <select
                  className="h-10 w-full rounded-md border border-input bg-background px-3 text-sm"
                  value={gFaculty}
                  onChange={(e) => setGFaculty(e.target.value)}
                >
                  <option value="">Sin facultad asignada</option>
                  {facultyList.map((fac) => (
                    <option key={fac.id} value={fac.id}>{fac.name}</option>
                  ))}
                </select>
                <div className="grid grid-cols-2 gap-2">
                  <Input placeholder="Código COL..." value={gCode} onChange={(e) => setGCode(e.target.value)} />
                  <select
                    className="h-10 rounded-md border border-input bg-background px-3 text-sm"
                    value={gCategory}
                    onChange={(e) => setGCategory(e.target.value)}
                  >
                    <option value="A1">Categoría A1</option>
                    <option value="A">Categoría A</option>
                    <option value="B">Categoría B</option>
                    <option value="C">Categoría C</option>
                    <option value="Reconocido">Reconocido</option>
                  </select>
                </div>
                <Input placeholder="Líder del grupo" value={gLeader} onChange={(e) => setGLeader(e.target.value)} />
                <Input placeholder="Correo del líder" value={gEmail} onChange={(e) => setGEmail(e.target.value)} />
                <Input placeholder="Líneas (separadas por coma)" value={gLines} onChange={(e) => setGLines(e.target.value)} />
                <Input placeholder="Palabras clave (separadas por coma)" value={gKeywords} onChange={(e) => setGKeywords(e.target.value)} />
                <Button className="w-full" type="submit" disabled={saveGroup.isPending}>
                  <Plus className="mr-1.5 h-4 w-4" />
                  {saveGroup.isPending ? "Guardando..." : editGroupId ? "Guardar cambios" : "Agregar grupo"}
                </Button>
              </form>
            </CardContent>
          </Card>

          <div className="space-y-3">
            {groups.isLoading ? (
              <LoadingState label="Cargando grupos de investigación..." />
            ) : groups.isError ? (
              <ErrorState message="No fue posible cargar los grupos de investigación." />
            ) : (groups.data ?? []).length === 0 ? (
              <EmptyState title="Sin grupos registrados" detail="Agrega los grupos de investigación o importa un CSV para recomendar equipos." />
            ) : (
              (groups.data ?? []).map((grp) => (
                <Card key={grp.id}>
                  <CardContent className="flex items-start justify-between gap-4 pt-5">
                    <div className="space-y-1.5">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-semibold">{grp.name}</span>
                        {grp.category ? <Badge tone="high">{grp.category}</Badge> : null}
                        {grp.colciencias_code ? <Badge tone="muted">{grp.colciencias_code}</Badge> : null}
                      </div>
                      {grp.leader_name ? (
                        <p className="text-xs text-muted-foreground">
                          Líder: {grp.leader_name} {grp.leader_email ? `(${grp.leader_email})` : ""}
                        </p>
                      ) : null}
                      {grp.research_lines.length > 0 ? (
                        <p className="text-xs text-muted-foreground">Líneas: {grp.research_lines.join(" · ")}</p>
                      ) : null}
                      {grp.keywords.length > 0 ? (
                        <div className="flex flex-wrap gap-1 pt-1">
                          {grp.keywords.map((kw) => (
                            <Badge key={kw} tone="muted">{kw}</Badge>
                          ))}
                        </div>
                      ) : null}
                    </div>
                    <div className="flex gap-1">
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => {
                          setEditGroupId(grp.id);
                          setGName(grp.name);
                          setGFaculty(grp.faculty_id ?? "");
                          setGCode(grp.colciencias_code ?? "");
                          setGCategory(grp.category || "A");
                          setGLeader(grp.leader_name);
                          setGEmail(grp.leader_email);
                          setGLines(grp.research_lines.join(", "));
                          setGKeywords(grp.keywords.join(", "));
                        }}
                      >
                        <Pencil className="h-4 w-4" />
                      </Button>
                      <Button variant="ghost" size="sm" onClick={() => deleteGroup.mutate(grp.id)}>
                        <Trash2 className="h-4 w-4 text-destructive" />
                      </Button>
                    </div>
                  </CardContent>
                </Card>
              ))
            )}
          </div>
        </div>
      )}

      {tab === "partners" && (
        <div className="grid gap-6 lg:grid-cols-[360px_1fr]">
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center justify-between text-base">
                <span>{editPartnerId ? "Editar aliado externo" : "Registrar aliado externo"}</span>
                {editPartnerId && (
                  <Button variant="ghost" size="icon" onClick={resetPartnerForm}>
                    <X className="h-4 w-4" />
                  </Button>
                )}
              </CardTitle>
              <CardDescription>Empresas, universidades, ONG o entidades para consorcios y contrapartidas.</CardDescription>
            </CardHeader>
            <CardContent>
              <form className="space-y-3" onSubmit={handlePartnerSubmit}>
                <Input placeholder="Nombre de la entidad aliada *" value={pName} onChange={(e) => setPName(e.target.value)} required />
                <div className="grid grid-cols-2 gap-2">
                  <select
                    className="h-10 rounded-md border border-input bg-background px-3 text-sm"
                    value={pType}
                    onChange={(e) => setPType(e.target.value)}
                  >
                    <option value="company">Empresa</option>
                    <option value="university">Universidad</option>
                    <option value="ngo">ONG / Fundación</option>
                    <option value="government">Entidad Pública</option>
                    <option value="international">Internacional</option>
                    <option value="other">Otro</option>
                  </select>
                  <select
                    className="h-10 rounded-md border border-input bg-background px-3 text-sm"
                    value={pAgreement}
                    onChange={(e) => setPAgreement(e.target.value)}
                  >
                    <option value="active">Convenio activo</option>
                    <option value="mou">MoU</option>
                    <option value="prospect">En gestión</option>
                    <option value="inactive">Inactivo</option>
                  </select>
                </div>
                <Input placeholder="País" value={pCountry} onChange={(e) => setPCountry(e.target.value)} />
                <Input placeholder="Sector / temática" value={pSector} onChange={(e) => setPSector(e.target.value)} />
                <Input placeholder="Contacto principal" value={pContact} onChange={(e) => setPContact(e.target.value)} />
                <Input placeholder="Capacidades (separadas por coma)" value={pCapabilities} onChange={(e) => setPCapabilities(e.target.value)} />
                <Button className="w-full" type="submit" disabled={savePartner.isPending}>
                  <Plus className="mr-1.5 h-4 w-4" />
                  {savePartner.isPending ? "Guardando..." : editPartnerId ? "Guardar cambios" : "Agregar aliado"}
                </Button>
              </form>
            </CardContent>
          </Card>

          <div className="space-y-3">
            {partners.isLoading ? (
              <LoadingState label="Cargando aliados externos..." />
            ) : partners.isError ? (
              <ErrorState message="No fue posible cargar los aliados externos." />
            ) : (partners.data ?? []).length === 0 ? (
              <EmptyState title="Sin aliados registrados" detail="Registra aliados o importa un CSV para sugerir consorcios." />
            ) : (
              (partners.data ?? []).map((partner) => (
                <Card key={partner.id}>
                  <CardContent className="flex items-start justify-between gap-4 pt-5">
                    <div className="space-y-1.5">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-semibold">{partner.name}</span>
                        <Badge tone="open">{partner.partner_type}</Badge>
                        <Badge tone={partner.agreement_status === "active" ? "healthy" : "muted"}>
                          {partner.agreement_status}
                        </Badge>
                      </div>
                      <p className="text-xs text-muted-foreground">
                        {partner.country}{partner.sector ? ` · ${partner.sector}` : ""}{partner.contact_name ? ` · Contacto: ${partner.contact_name}` : ""}
                      </p>
                      {partner.capabilities.length > 0 ? (
                        <div className="flex flex-wrap gap-1 pt-1">
                          {partner.capabilities.map((cap) => (
                            <Badge key={cap} tone="muted">{cap}</Badge>
                          ))}
                        </div>
                      ) : null}
                    </div>
                    <div className="flex gap-1">
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => {
                          setEditPartnerId(partner.id);
                          setPName(partner.name);
                          setPType(partner.partner_type);
                          setPCountry(partner.country);
                          setPSector(partner.sector);
                          setPContact(partner.contact_name);
                          setPCapabilities(partner.capabilities.join(", "));
                          setPAgreement(partner.agreement_status);
                        }}
                      >
                        <Pencil className="h-4 w-4" />
                      </Button>
                      <Button variant="ghost" size="sm" onClick={() => deletePartner.mutate(partner.id)}>
                        <Trash2 className="h-4 w-4 text-destructive" />
                      </Button>
                    </div>
                  </CardContent>
                </Card>
              ))
            )}
          </div>
        </div>
      )}

      {tab === "assets" && (
        <div className="grid gap-6 lg:grid-cols-[360px_1fr]">
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center justify-between text-base">
                <span>{editAssetId ? "Editar activo institucional" : "Registrar activo institucional"}</span>
                {editAssetId && (
                  <Button variant="ghost" size="icon" onClick={resetAssetForm}>
                    <X className="h-4 w-4" />
                  </Button>
                )}
              </CardTitle>
              <CardDescription>Laboratorios, capacidades, proyectos previos o indicadores para el copiloto.</CardDescription>
            </CardHeader>
            <CardContent>
              <form className="space-y-3" onSubmit={handleAssetSubmit}>
                <select
                  className="h-10 w-full rounded-md border border-input bg-background px-3 text-sm"
                  value={aType}
                  onChange={(e) => setAType(e.target.value)}
                >
                  <option value="laboratory">Laboratorio</option>
                  <option value="capacity">Capacidad técnica</option>
                  <option value="project">Proyecto previo exitoso</option>
                  <option value="endorsement_template">Plantilla de aval</option>
                  <option value="indicator">Indicador institucional</option>
                </select>
                <Input placeholder="Título del activo *" value={aTitle} onChange={(e) => setATitle(e.target.value)} required />
                <select
                  className="h-10 w-full rounded-md border border-input bg-background px-3 text-sm"
                  value={aFaculty}
                  onChange={(e) => setAFaculty(e.target.value)}
                >
                  <option value="">Transversal (toda la institución)</option>
                  {facultyList.map((fac) => (
                    <option key={fac.id} value={fac.id}>{fac.name}</option>
                  ))}
                </select>
                <textarea
                  className="min-h-24 w-full rounded-md border border-input bg-background p-3 text-sm"
                  placeholder="Descripción técnica, equipos disponibles o resultados verificables..."
                  value={aDesc}
                  onChange={(e) => setADesc(e.target.value)}
                />
                <Input placeholder="Etiquetas (separadas por coma)" value={aTags} onChange={(e) => setATags(e.target.value)} />
                <Button className="w-full" type="submit" disabled={saveAsset.isPending}>
                  <Plus className="mr-1.5 h-4 w-4" />
                  {saveAsset.isPending ? "Guardando..." : editAssetId ? "Guardar cambios" : "Guardar en memoria"}
                </Button>
              </form>
            </CardContent>
          </Card>

          <div className="space-y-3">
            {assets.isLoading ? (
              <LoadingState label="Cargando memoria institucional..." />
            ) : assets.isError ? (
              <ErrorState message="No fue posible cargar la memoria institucional." />
            ) : (assets.data ?? []).length === 0 ? (
              <EmptyState title="Memoria institucional vacía" detail="Agrega laboratorios o importa un CSV para alimentar el copiloto de propuestas." />
            ) : (
              (assets.data ?? []).map((asset) => (
                <Card key={asset.id}>
                  <CardContent className="flex items-start justify-between gap-4 pt-5">
                    <div className="space-y-1.5">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-semibold">{asset.title}</span>
                        <Badge tone="medium">{asset.asset_type}</Badge>
                      </div>
                      {asset.description ? (
                        <p className="text-sm text-muted-foreground">{asset.description}</p>
                      ) : null}
                      {asset.tags.length > 0 ? (
                        <div className="flex flex-wrap gap-1 pt-1">
                          {asset.tags.map((tag) => (
                            <Badge key={tag} tone="muted">{tag}</Badge>
                          ))}
                        </div>
                      ) : null}
                    </div>
                    <div className="flex gap-1">
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => {
                          setEditAssetId(asset.id);
                          setAType(asset.asset_type);
                          setATitle(asset.title);
                          setAFaculty(asset.faculty_id ?? "");
                          setADesc(asset.description);
                          setATags(asset.tags.join(", "));
                        }}
                      >
                        <Pencil className="h-4 w-4" />
                      </Button>
                      <Button variant="ghost" size="sm" onClick={() => deleteAsset.mutate(asset.id)}>
                        <Trash2 className="h-4 w-4 text-destructive" />
                      </Button>
                    </div>
                  </CardContent>
                </Card>
              ))
            )}
          </div>
        </div>
      )}
    </div>
  );
}
