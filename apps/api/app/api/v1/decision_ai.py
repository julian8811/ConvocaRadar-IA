"""Wave 3 Decision AI HTTP endpoints: TdR analysis, grounded Q&A, Go/No-Go, Executive Brief."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.api.deps import get_current_organization, get_current_user
from app.core.storage import read_bytes
from app.db.session import get_db
from app.services.alerts import confirmed_match_filter
from app.models import (
    Faculty,
    Opportunity,
    OpportunityAxisMatch,
    OpportunityChecklistItem,
    OpportunityDocument,
    Organization,
    OrganizationProfile,
    ProposalBudget,
    User,
)
from app.schemas import (
    AutoFetchTdrRequest,
    AutoFetchTdrResult,
    EligibilityCheckRead,
    OpportunityQaRead,
    OpportunityQaRequest,
    ProposalBudgetRead,
    ProposalBudgetUpsert,
    ProposalDraftRequest,
    ProposalDraftRead,
    TdrAnalysisRead,
)
from app.services import audit, is_noise_payload
from app.services.decision_ai import (
    analyze_tdr_text,
    answer_opportunity_question,
    ensure_document_text,
    evaluate_eligibility,
    generate_executive_brief,
)
from app.services.proposal_copilot import generate_proposal_draft_async
from app.services.tdr_ingestor import (
    auto_fetch_tdr_documents,
    export_budget_xlsx,
    serialize_budget,
)

router = APIRouter()


def _get_opp(db: Session, opportunity_id: str, organization: Organization) -> Opportunity:
    opp = db.scalar(
        select(Opportunity).where(
            Opportunity.id == opportunity_id,
            or_(
                Opportunity.organization_id == organization.id,
                Opportunity.organization_id.is_(None),
            ),
        )
    )
    if not opp or is_noise_payload(opp.title, opp.summary, opp.raw_text):
        raise HTTPException(status_code=404, detail="Opportunity not found")
    return opp


def _matched_faculty_names(db: Session, opportunity_id: str, organization_id: str) -> list[str]:
    """Faculties feeding the eligibility verdict and the executive brief.

    Only ``confirmed`` matches qualify: an unverified machine suggestion must not
    move a Go/No-Go decision. An empty list is valid and simply means no faculty
    context is attached.
    """
    rows = list(
        db.scalars(
            select(Faculty.name)
            .join(OpportunityAxisMatch, OpportunityAxisMatch.faculty_id == Faculty.id)
            .where(
                OpportunityAxisMatch.opportunity_id == opportunity_id,
                OpportunityAxisMatch.organization_id == organization_id,
                confirmed_match_filter(),
            )
            .order_by(OpportunityAxisMatch.final_score.desc())
        )
    )
    return list(dict.fromkeys(rows))


@router.post("/opportunities/{opportunity_id}/documents/{document_id}/analyze", response_model=TdrAnalysisRead)
def analyze_opportunity_document(
    opportunity_id: str,
    document_id: str,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> TdrAnalysisRead:
    opp = _get_opp(db, opportunity_id, organization)
    doc = db.scalar(
        select(OpportunityDocument).where(
            OpportunityDocument.id == document_id,
            OpportunityDocument.opportunity_id == opp.id,
        )
    )
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    text = ensure_document_text(doc, read_bytes)
    result = analyze_tdr_text(doc, text)
    audit(db, "analyze_tdr_document", "opportunity_document", user, doc.id)
    db.commit()
    return TdrAnalysisRead(**result)


@router.post("/opportunities/{opportunity_id}/qa", response_model=OpportunityQaRead)
def ask_opportunity_qa(
    opportunity_id: str,
    payload: OpportunityQaRequest,
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> OpportunityQaRead:
    opp = _get_opp(db, opportunity_id, organization)
    docs = list(
        db.scalars(
            select(OpportunityDocument).where(OpportunityDocument.opportunity_id == opp.id)
        )
    )
    for doc in docs:
        if not doc.text_content:
            ensure_document_text(doc, read_bytes)
    result = answer_opportunity_question(opp, docs, payload.question)
    return OpportunityQaRead(**result)


@router.post("/opportunities/{opportunity_id}/eligibility-check", response_model=EligibilityCheckRead)
def check_opportunity_eligibility(
    opportunity_id: str,
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> EligibilityCheckRead:
    opp = _get_opp(db, opportunity_id, organization)
    profile = db.scalar(
        select(OrganizationProfile).where(OrganizationProfile.organization_id == organization.id)
    )
    faculties = _matched_faculty_names(db, opp.id, organization.id)
    result = evaluate_eligibility(opp, profile, faculties)
    return EligibilityCheckRead(**result)


@router.get("/opportunities/{opportunity_id}/brief")
def download_opportunity_brief(
    opportunity_id: str,
    format: str = Query(default="md", pattern="^(md|html)$"),
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> Response:
    opp = _get_opp(db, opportunity_id, organization)
    profile = db.scalar(
        select(OrganizationProfile).where(OrganizationProfile.organization_id == organization.id)
    )
    faculties = _matched_faculty_names(db, opp.id, organization.id)
    eligibility = evaluate_eligibility(opp, profile, faculties)
    checklist = list(
        db.scalars(
            select(OpportunityChecklistItem).where(
                OpportunityChecklistItem.opportunity_id == opp.id,
                OpportunityChecklistItem.organization_id == organization.id,
            )
        )
    )
    content, media_type = generate_executive_brief(
        opp, organization, eligibility, faculties, checklist, fmt=format
    )
    ext = "html" if format == "html" else "md"
    return Response(
        content,
        media_type=media_type,
        headers={
            "Content-Disposition": f"attachment; filename=ficha-ejecutiva-{opp.id[:8]}.{ext}"
        },
    )


@router.post("/opportunities/{opportunity_id}/documents/auto-fetch", response_model=AutoFetchTdrResult)
async def auto_fetch_opportunity_tdr(
    opportunity_id: str,
    payload: AutoFetchTdrRequest | None = None,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> AutoFetchTdrResult:
    opp = _get_opp(db, opportunity_id, organization)
    req = payload or AutoFetchTdrRequest()
    result = await auto_fetch_tdr_documents(
        db, opp, max_files=req.max_files, run_analysis=req.run_analysis
    )
    audit(db, "auto_fetch_tdr", "opportunity", user, opp.id)
    db.commit()
    return AutoFetchTdrResult(**result)


@router.get("/opportunities/{opportunity_id}/budget", response_model=ProposalBudgetRead)
def get_opportunity_budget(
    opportunity_id: str,
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> ProposalBudgetRead:
    opp = _get_opp(db, opportunity_id, organization)
    budget = db.scalar(
        select(ProposalBudget).where(
            ProposalBudget.organization_id == organization.id,
            ProposalBudget.opportunity_id == opp.id,
        )
    )
    if not budget:
        budget = ProposalBudget(
            organization_id=organization.id,
            opportunity_id=opp.id,
            currency=opp.funding_amount_currency or "COP",
            items=[],
            notes="",
        )
        db.add(budget)
        db.commit()
        db.refresh(budget)
    return serialize_budget(budget)


@router.put("/opportunities/{opportunity_id}/budget", response_model=ProposalBudgetRead)
def upsert_opportunity_budget(
    opportunity_id: str,
    payload: ProposalBudgetUpsert,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ProposalBudgetRead:
    opp = _get_opp(db, opportunity_id, organization)
    budget = db.scalar(
        select(ProposalBudget).where(
            ProposalBudget.organization_id == organization.id,
            ProposalBudget.opportunity_id == opp.id,
        )
    )
    items_dicts = [item.model_dump() for item in payload.items]
    req = round(sum(item.requested_amount for item in payload.items), 2)
    cash = round(sum(item.cofinancing_cash for item in payload.items), 2)
    inkind = round(sum(item.cofinancing_inkind for item in payload.items), 2)
    if not budget:
        budget = ProposalBudget(
            organization_id=organization.id,
            opportunity_id=opp.id,
            created_by=user.id,
            currency=payload.currency.upper(),
            total_requested=req,
            total_cofinancing_cash=cash,
            total_cofinancing_inkind=inkind,
            items=items_dicts,
            notes=payload.notes,
        )
        db.add(budget)
    else:
        budget.currency = payload.currency.upper()
        budget.total_requested = req
        budget.total_cofinancing_cash = cash
        budget.total_cofinancing_inkind = inkind
        budget.items = items_dicts
        budget.notes = payload.notes
    audit(db, "upsert_proposal_budget", "proposal_budget", user, opp.id)
    db.commit()
    db.refresh(budget)
    return serialize_budget(budget)


@router.get("/opportunities/{opportunity_id}/budget/export.xlsx")
def download_opportunity_budget_xlsx(
    opportunity_id: str,
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> Response:
    opp = _get_opp(db, opportunity_id, organization)
    budget = db.scalar(
        select(ProposalBudget).where(
            ProposalBudget.organization_id == organization.id,
            ProposalBudget.opportunity_id == opp.id,
        )
    )
    if not budget:
        budget = ProposalBudget(
            organization_id=organization.id,
            opportunity_id=opp.id,
            currency=opp.funding_amount_currency or "COP",
            items=[],
            notes="",
        )
        db.add(budget)
        db.commit()
        db.refresh(budget)
    budget_read = serialize_budget(budget)
    content = export_budget_xlsx(opp, organization, budget_read)
    return Response(
        content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f"attachment; filename=presupuesto-{opp.id[:8]}.xlsx"
        },
    )


@router.post("/opportunities/{opportunity_id}/proposal-draft", response_model=None)
async def create_proposal_draft(
    opportunity_id: str,
    payload: ProposalDraftRequest | None = None,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ProposalDraftRead | Response:
    from app.services.doc_builder import build_docx_bytes

    opp = _get_opp(db, opportunity_id, organization)
    req = payload or ProposalDraftRequest()
    draft = await generate_proposal_draft_async(
        db,
        organization,
        opp,
        project_title=req.project_title,
        lead_group_id=req.lead_group_id,
        partner_ids=req.partner_ids,
        extra_context=req.extra_context,
        use_llm=req.use_llm,
    )
    audit(db, "generate_proposal_draft", "opportunity", user, opp.id)
    db.commit()
    if req.format == "docx":
        metadata = [
            ("Entidad financiadora", f"{opp.entity} ({opp.country})"),
            ("Convocatoria", opp.title),
            ("Financiación reportada", opp.funding_amount_raw or "Por validar"),
            ("Grupos recomendados", ", ".join(draft["matched_groups"]) or "Por definir"),
            ("Activos vinculados", ", ".join(draft["matched_assets"]) or "Por definir"),
        ]
        docx_sections = [(sec["heading"], sec["content"]) for sec in draft["sections"]]
        content = build_docx_bytes(
            title=draft["project_title"],
            subtitle=f"Borrador de propuesta ({draft['mode'].upper()}) — {organization.name}",
            metadata=metadata,
            sections=docx_sections,
        )
        return Response(
            content,
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={
                "Content-Disposition": f"attachment; filename=borrador-propuesta-{opp.id[:8]}.docx"
            },
        )
    if req.format == "md":
        return Response(
            draft["markdown"],
            media_type="text/markdown; charset=utf-8",
            headers={
                "Content-Disposition": f"attachment; filename=borrador-propuesta-{opp.id[:8]}.md"
            },
        )
    return ProposalDraftRead(**draft)
