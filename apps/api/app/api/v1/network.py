"""Pillar 1 & 3 endpoints: Research Groups (GrupLAC), External Partners, Institutional Memory, Team Matching."""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import Response
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.api.deps import get_current_organization, get_current_user
from app.db.session import get_db
from app.models import (
    ExternalPartner,
    InstitutionalAsset,
    Opportunity,
    Organization,
    ResearchGroup,
    User,
)
from app.schemas import (
    ExternalPartnerCreate,
    ExternalPartnerRead,
    ExternalPartnerUpdate,
    InstitutionalAssetCreate,
    InstitutionalAssetRead,
    InstitutionalAssetUpdate,
    NetworkImportResult,
    RecommendedTeamRead,
    ResearchGroupCreate,
    ResearchGroupRead,
    ResearchGroupUpdate,
)
from app.services import audit
from app.services.network import recommend_team_for_opportunity

router = APIRouter()


def _get_group_for_org(db: Session, group_id: str, org_id: str) -> ResearchGroup:
    row = db.scalar(
        select(ResearchGroup).where(
            ResearchGroup.id == group_id, ResearchGroup.organization_id == org_id
        )
    )
    if not row:
        raise HTTPException(status_code=404, detail="Research group not found")
    return row


def _get_partner_for_org(db: Session, partner_id: str, org_id: str) -> ExternalPartner:
    row = db.scalar(
        select(ExternalPartner).where(
            ExternalPartner.id == partner_id, ExternalPartner.organization_id == org_id
        )
    )
    if not row:
        raise HTTPException(status_code=404, detail="External partner not found")
    return row


def _get_asset_for_org(db: Session, asset_id: str, org_id: str) -> InstitutionalAsset:
    row = db.scalar(
        select(InstitutionalAsset).where(
            InstitutionalAsset.id == asset_id, InstitutionalAsset.organization_id == org_id
        )
    )
    if not row:
        raise HTTPException(status_code=404, detail="Institutional asset not found")
    return row


# ── Research Groups ───────────────────────────────────────────────────────────
@router.get("/research-groups", response_model=list[ResearchGroupRead])
def list_research_groups(
    faculty_id: str | None = Query(default=None),
    active_only: bool = Query(default=False),
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> list[ResearchGroup]:
    stmt = select(ResearchGroup).where(ResearchGroup.organization_id == organization.id)
    if faculty_id:
        stmt = stmt.where(ResearchGroup.faculty_id == faculty_id)
    if active_only:
        stmt = stmt.where(ResearchGroup.active.is_(True))
    return list(db.scalars(stmt.order_by(ResearchGroup.name.asc())))


@router.post("/research-groups", response_model=ResearchGroupRead, status_code=201)
def create_research_group(
    payload: ResearchGroupCreate,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ResearchGroup:
    group = ResearchGroup(
        organization_id=organization.id,
        **payload.model_dump(),
    )
    db.add(group)
    db.flush()
    audit(db, "create_research_group", "research_group", user, group.id)
    db.commit()
    db.refresh(group)
    return group


@router.patch("/research-groups/{group_id}", response_model=ResearchGroupRead)
def update_research_group(
    group_id: str,
    payload: ResearchGroupUpdate,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ResearchGroup:
    group = _get_group_for_org(db, group_id, organization.id)
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(group, field, value)
    audit(db, "update_research_group", "research_group", user, group.id)
    db.commit()
    db.refresh(group)
    return group


@router.delete("/research-groups/{group_id}", status_code=204)
def delete_research_group(
    group_id: str,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    group = _get_group_for_org(db, group_id, organization.id)
    audit(db, "delete_research_group", "research_group", user, group.id)
    db.delete(group)
    db.commit()


# ── External Partners ─────────────────────────────────────────────────────────
@router.get("/external-partners", response_model=list[ExternalPartnerRead])
def list_external_partners(
    partner_type: str | None = Query(default=None),
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> list[ExternalPartner]:
    stmt = select(ExternalPartner).where(ExternalPartner.organization_id == organization.id)
    if partner_type:
        stmt = stmt.where(ExternalPartner.partner_type == partner_type)
    return list(db.scalars(stmt.order_by(ExternalPartner.name.asc())))


@router.post("/external-partners", response_model=ExternalPartnerRead, status_code=201)
def create_external_partner(
    payload: ExternalPartnerCreate,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ExternalPartner:
    partner = ExternalPartner(
        organization_id=organization.id,
        **payload.model_dump(),
    )
    db.add(partner)
    db.flush()
    audit(db, "create_external_partner", "external_partner", user, partner.id)
    db.commit()
    db.refresh(partner)
    return partner


@router.patch("/external-partners/{partner_id}", response_model=ExternalPartnerRead)
def update_external_partner(
    partner_id: str,
    payload: ExternalPartnerUpdate,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ExternalPartner:
    partner = _get_partner_for_org(db, partner_id, organization.id)
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(partner, field, value)
    audit(db, "update_external_partner", "external_partner", user, partner.id)
    db.commit()
    db.refresh(partner)
    return partner


@router.delete("/external-partners/{partner_id}", status_code=204)
def delete_external_partner(
    partner_id: str,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    partner = _get_partner_for_org(db, partner_id, organization.id)
    audit(db, "delete_external_partner", "external_partner", user, partner.id)
    db.delete(partner)
    db.commit()


# ── Institutional Memory Assets ───────────────────────────────────────────────
@router.get("/institutional-assets", response_model=list[InstitutionalAssetRead])
def list_institutional_assets(
    asset_type: str | None = Query(default=None),
    faculty_id: str | None = Query(default=None),
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> list[InstitutionalAsset]:
    stmt = select(InstitutionalAsset).where(InstitutionalAsset.organization_id == organization.id)
    if asset_type:
        stmt = stmt.where(InstitutionalAsset.asset_type == asset_type)
    if faculty_id:
        stmt = stmt.where(InstitutionalAsset.faculty_id == faculty_id)
    return list(db.scalars(stmt.order_by(InstitutionalAsset.created_at.desc())))


@router.post("/institutional-assets", response_model=InstitutionalAssetRead, status_code=201)
def create_institutional_asset(
    payload: InstitutionalAssetCreate,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> InstitutionalAsset:
    asset = InstitutionalAsset(
        organization_id=organization.id,
        **payload.model_dump(),
    )
    db.add(asset)
    db.flush()
    audit(db, "create_institutional_asset", "institutional_asset", user, asset.id)
    db.commit()
    db.refresh(asset)
    return asset


@router.patch("/institutional-assets/{asset_id}", response_model=InstitutionalAssetRead)
def update_institutional_asset(
    asset_id: str,
    payload: InstitutionalAssetUpdate,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> InstitutionalAsset:
    asset = _get_asset_for_org(db, asset_id, organization.id)
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(asset, field, value)
    audit(db, "update_institutional_asset", "institutional_asset", user, asset.id)
    db.commit()
    db.refresh(asset)
    return asset


@router.delete("/institutional-assets/{asset_id}", status_code=204)
def delete_institutional_asset(
    asset_id: str,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    asset = _get_asset_for_org(db, asset_id, organization.id)
    audit(db, "delete_institutional_asset", "institutional_asset", user, asset.id)
    db.delete(asset)
    db.commit()


# ── Recommended Team for Opportunity ──────────────────────────────────────────
@router.get("/opportunities/{opportunity_id}/recommended-team", response_model=RecommendedTeamRead)
def get_recommended_team(
    opportunity_id: str,
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> RecommendedTeamRead:
    opp = db.scalar(
        select(Opportunity).where(
            Opportunity.id == opportunity_id,
            or_(Opportunity.organization_id == organization.id, Opportunity.organization_id.is_(None)),
        )
    )
    if not opp:
        raise HTTPException(status_code=404, detail="Opportunity not found")
    data = recommend_team_for_opportunity(db, organization.id, opp)
    return RecommendedTeamRead(**data)


_IMPORT_TEMPLATES: dict[str, tuple[list[str], list[str]]] = {
    "groups": (
        ["name", "colciencias_code", "category", "leader_name", "leader_email", "research_lines", "keywords", "gruplac_url"],
        ["Grupo Biotecnología Aplicada", "COL0123456", "A1", "Dra. María Gómez", "mgomez@colmayor.edu.co", "Biotecnología|Salud pública", "bioeconomia|genomica", "https://scienti.minciencias.gov.co/gruplac"],
    ),
    "partners": (
        ["name", "partner_type", "country", "sector", "website", "contact_name", "contact_email", "capabilities", "agreement_status", "notes"],
        ["BioLabs Medellín SAS", "company", "Colombia", "Biotecnología y salud", "https://biolabs.example.co", "Carlos Ruiz", "cruiz@biolabs.example.co", "validacion clinica|prototipado", "active", "Convenio marco vigente"],
    ),
    "assets": (
        ["asset_type", "title", "description", "tags", "evidence_url"],
        ["laboratory", "Laboratorio de Biología Molecular", "Equipos qPCR, secuenciación y cultivo celular certificados", "genomica|salud|laboratorio", "https://colmayor.edu.co/laboratorios"],
    ),
}


def _split_multi(raw: str) -> list[str]:
    import re

    return [part.strip() for part in re.split(r"[|,]", raw or "") if part.strip()]


def _parse_tabular_upload(filename: str, content: bytes) -> list[dict[str, str]]:
    import csv
    import io

    if content[:2] == b"PK" or filename.lower().endswith(".xlsx"):
        from openpyxl import load_workbook

        wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        ws = wb.active
        if ws is None:
            # A workbook with no active sheet has nothing to import; returning
            # no rows beats raising AttributeError on the upload path.
            return []
        rows_iter = ws.iter_rows(values_only=True)
        headers = [str(c or "").strip().lower() for c in next(rows_iter, ())]
        parsed: list[dict[str, str]] = []
        for row in rows_iter:
            item = {
                headers[idx]: str(val if val is not None else "").strip()
                for idx, val in enumerate(row)
                if idx < len(headers) and headers[idx]
            }
            if any(item.values()):
                parsed.append(item)
        return parsed

    text = content.decode("utf-8-sig", errors="replace")
    first_line = text.splitlines()[0] if text.splitlines() else ""
    delimiter = ";" if first_line.count(";") >= first_line.count(",") else ","
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    return [
        {str(k or "").strip().lower(): str(v or "").strip() for k, v in row.items() if k}
        for row in reader
        if any(str(v or "").strip() for v in row.values())
    ]


@router.get("/network/import-template")
def download_network_import_template(
    entity: str = Query(pattern="^(groups|partners|assets)$"),
) -> Response:
    headers, sample = _IMPORT_TEMPLATES[entity]
    csv_body = "\ufeff" + ";".join(headers) + "\n" + ";".join(sample) + "\n"
    return Response(
        csv_body.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=plantilla-{entity}.csv"},
    )


@router.post("/network/import", response_model=NetworkImportResult)
async def bulk_import_network(
    entity: str = Query(pattern="^(groups|partners|assets)$"),
    file: UploadFile = File(...),
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> NetworkImportResult:
    raw = await file.read(5 * 1024 * 1024 + 1)
    if len(raw) > 5 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="El archivo supera el límite de 5 MB")

    try:
        rows = _parse_tabular_upload(file.filename or "import.csv", raw)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"No se pudo leer el archivo CSV/XLSX: {exc}")

    created = 0
    skipped = 0
    errors: list[str] = []

    if entity == "groups":
        existing_names = {
            n.strip().lower()
            for n in db.scalars(
                select(ResearchGroup.name).where(ResearchGroup.organization_id == organization.id)
            )
        }
        for idx, row in enumerate(rows, start=2):
            name = (row.get("name") or row.get("nombre") or "").strip()
            if len(name) < 2:
                errors.append(f"Fila {idx}: falta nombre del grupo")
                continue
            if name.lower() in existing_names:
                skipped += 1
                continue
            existing_names.add(name.lower())
            db.add(
                ResearchGroup(
                    organization_id=organization.id,
                    name=name[:240],
                    colciencias_code=(row.get("colciencias_code") or row.get("codigo") or None),
                    category=(row.get("category") or row.get("categoria") or "").strip(),
                    leader_name=(row.get("leader_name") or row.get("lider") or "").strip(),
                    leader_email=(row.get("leader_email") or row.get("correo") or "").strip(),
                    research_lines=_split_multi(row.get("research_lines") or row.get("lineas") or ""),
                    keywords=_split_multi(row.get("keywords") or row.get("palabras_clave") or ""),
                    gruplac_url=(row.get("gruplac_url") or None),
                )
            )
            created += 1

    elif entity == "partners":
        existing_names = {
            n.strip().lower()
            for n in db.scalars(
                select(ExternalPartner.name).where(ExternalPartner.organization_id == organization.id)
            )
        }
        valid_types = {"company", "university", "ngo", "government", "international", "other"}
        valid_agreements = {"active", "mou", "prospect", "inactive"}
        for idx, row in enumerate(rows, start=2):
            name = (row.get("name") or row.get("nombre") or "").strip()
            if len(name) < 2:
                errors.append(f"Fila {idx}: falta nombre del aliado")
                continue
            if name.lower() in existing_names:
                skipped += 1
                continue
            existing_names.add(name.lower())
            ptype = (row.get("partner_type") or row.get("tipo") or "company").strip().lower()
            if ptype not in valid_types:
                ptype = "other"
            agreement = (row.get("agreement_status") or row.get("convenio") or "active").strip().lower()
            if agreement not in valid_agreements:
                agreement = "active"
            db.add(
                ExternalPartner(
                    organization_id=organization.id,
                    name=name[:240],
                    partner_type=ptype,
                    country=(row.get("country") or row.get("pais") or "Colombia").strip(),
                    sector=(row.get("sector") or "").strip(),
                    website=(row.get("website") or None),
                    contact_name=(row.get("contact_name") or row.get("contacto") or "").strip(),
                    contact_email=(row.get("contact_email") or "").strip(),
                    capabilities=_split_multi(row.get("capabilities") or row.get("capacidades") or ""),
                    agreement_status=agreement,
                    notes=(row.get("notes") or row.get("notas") or "").strip(),
                )
            )
            created += 1

    elif entity == "assets":
        existing_titles = {
            t.strip().lower()
            for t in db.scalars(
                select(InstitutionalAsset.title).where(InstitutionalAsset.organization_id == organization.id)
            )
        }
        valid_asset_types = {"laboratory", "capacity", "project", "endorsement_template", "indicator"}
        for idx, row in enumerate(rows, start=2):
            title = (row.get("title") or row.get("titulo") or row.get("name") or "").strip()
            if len(title) < 2:
                errors.append(f"Fila {idx}: falta título del activo")
                continue
            if title.lower() in existing_titles:
                skipped += 1
                continue
            existing_titles.add(title.lower())
            atype = (row.get("asset_type") or row.get("tipo") or "capacity").strip().lower()
            if atype not in valid_asset_types:
                atype = "capacity"
            db.add(
                InstitutionalAsset(
                    organization_id=organization.id,
                    asset_type=atype,
                    title=title[:240],
                    description=(row.get("description") or row.get("descripcion") or "").strip(),
                    tags=_split_multi(row.get("tags") or row.get("etiquetas") or ""),
                    evidence_url=(row.get("evidence_url") or None),
                )
            )
            created += 1

    audit(db, f"bulk_import_{entity}", entity, user, organization.id, metadata={"created": created, "skipped": skipped})
    db.commit()
    return NetworkImportResult(entity=entity, created=created, skipped=skipped, errors=errors[:20])
