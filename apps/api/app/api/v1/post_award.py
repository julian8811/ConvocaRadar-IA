"""Pillar 5 endpoints: Post-Award tracking, deliverables, evaluator feedback, and lessons learned."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.api.deps import get_current_organization, get_current_user
from app.db.session import get_db
from app.models import (
    EndorsementRequest,
    Opportunity,
    Organization,
    PostAwardRecord,
    User,
)
from app.schemas import DeliverableItem, PostAwardCreate, PostAwardRead, PostAwardUpdate
from app.services import audit

router = APIRouter()


def _serialize_post_award(row: PostAwardRecord) -> PostAwardRead:
    deliverables = [DeliverableItem(**raw) for raw in (row.deliverables or [])]
    return PostAwardRead(
        id=row.id,
        organization_id=row.organization_id,
        opportunity_id=row.opportunity_id,
        endorsement_request_id=row.endorsement_request_id,
        project_title=row.project_title,
        outcome=row.outcome,
        awarded_amount=row.awarded_amount,
        currency=row.currency,
        submitted_at=row.submitted_at,
        decision_at=row.decision_at,
        evaluator_feedback=row.evaluator_feedback or "",
        lessons_learned=row.lessons_learned or "",
        deliverables=deliverables,
        created_by=row.created_by,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _get_record_for_org(db: Session, record_id: str, org_id: str) -> PostAwardRecord:
    row = db.scalar(
        select(PostAwardRecord).where(
            PostAwardRecord.id == record_id, PostAwardRecord.organization_id == org_id
        )
    )
    if not row:
        raise HTTPException(status_code=404, detail="Post-award record not found")
    return row


@router.get("/post-award", response_model=list[PostAwardRead])
def list_post_award_records(
    outcome: str | None = Query(default=None),
    opportunity_id: str | None = Query(default=None),
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> list[PostAwardRead]:
    stmt = select(PostAwardRecord).where(PostAwardRecord.organization_id == organization.id)
    if outcome:
        stmt = stmt.where(PostAwardRecord.outcome == outcome)
    if opportunity_id:
        stmt = stmt.where(PostAwardRecord.opportunity_id == opportunity_id)
    rows = list(db.scalars(stmt.order_by(PostAwardRecord.created_at.desc())))
    return [_serialize_post_award(row) for row in rows]


@router.get("/opportunities/{opportunity_id}/post-award", response_model=list[PostAwardRead])
def list_opportunity_post_award(
    opportunity_id: str,
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> list[PostAwardRead]:
    rows = list(
        db.scalars(
            select(PostAwardRecord)
            .where(
                PostAwardRecord.organization_id == organization.id,
                PostAwardRecord.opportunity_id == opportunity_id,
            )
            .order_by(PostAwardRecord.created_at.desc())
        )
    )
    return [_serialize_post_award(row) for row in rows]


@router.post("/post-award", response_model=PostAwardRead, status_code=201)
def create_post_award_record(
    payload: PostAwardCreate,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PostAwardRead:
    opp: Opportunity | None = None
    if payload.opportunity_id:
        opp = db.scalar(
            select(Opportunity).where(
                Opportunity.id == payload.opportunity_id,
                or_(Opportunity.organization_id == organization.id, Opportunity.organization_id.is_(None)),
            )
        )
        if not opp:
            raise HTTPException(status_code=404, detail="Opportunity not found")

    if payload.endorsement_request_id:
        er = db.scalar(
            select(EndorsementRequest).where(
                EndorsementRequest.id == payload.endorsement_request_id,
                EndorsementRequest.organization_id == organization.id,
            )
        )
        if not er:
            raise HTTPException(status_code=404, detail="Endorsement request not found")

    row = PostAwardRecord(
        organization_id=organization.id,
        opportunity_id=payload.opportunity_id,
        endorsement_request_id=payload.endorsement_request_id,
        project_title=payload.project_title,
        outcome=payload.outcome,
        awarded_amount=payload.awarded_amount,
        currency=payload.currency.upper(),
        submitted_at=payload.submitted_at,
        decision_at=payload.decision_at,
        evaluator_feedback=payload.evaluator_feedback,
        lessons_learned=payload.lessons_learned,
        deliverables=[item.model_dump() for item in payload.deliverables],
        created_by=user.id,
    )
    db.add(row)
    db.flush()

    if opp is not None and payload.outcome == "awarded":
        opp.user_status = "won"
        if payload.awarded_amount is not None:
            opp.awarded_amount = payload.awarded_amount

    audit(db, "create_post_award_record", "post_award_record", user, row.id)
    db.commit()
    db.refresh(row)
    return _serialize_post_award(row)


@router.patch("/post-award/{record_id}", response_model=PostAwardRead)
def update_post_award_record(
    record_id: str,
    payload: PostAwardUpdate,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PostAwardRead:
    row = _get_record_for_org(db, record_id, organization.id)
    data = payload.model_dump(exclude_unset=True)
    if "deliverables" in data and payload.deliverables is not None:
        data["deliverables"] = [item.model_dump() for item in payload.deliverables]
    if "currency" in data and data["currency"]:
        data["currency"] = str(data["currency"]).upper()
    for field, value in data.items():
        setattr(row, field, value)

    if row.opportunity_id and row.outcome == "awarded":
        opp = db.get(Opportunity, row.opportunity_id)
        if opp is not None:
            opp.user_status = "won"
            if row.awarded_amount is not None:
                opp.awarded_amount = row.awarded_amount

    audit(db, "update_post_award_record", "post_award_record", user, row.id)
    db.commit()
    db.refresh(row)
    return _serialize_post_award(row)


@router.delete("/post-award/{record_id}", status_code=204)
def delete_post_award_record(
    record_id: str,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    row = _get_record_for_org(db, record_id, organization.id)
    audit(db, "delete_post_award_record", "post_award_record", user, row.id)
    db.delete(row)
    db.commit()
