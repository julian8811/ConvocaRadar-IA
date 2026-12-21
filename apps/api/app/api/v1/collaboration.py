"""Wave 2 Collaboration API: workflow board, checklists, notes, members/RBAC, endorsements, calendar."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.api.deps import get_current_organization, get_current_user, require_roles
from app.db.session import get_db
from app.models import (
    Alert,
    EndorsementRequest,
    Faculty,
    Opportunity,
    OpportunityChecklistItem,
    OpportunityNote,
    OpportunityStatus,
    Organization,
    User,
)
from app.schemas import (
    CalendarEventRead,
    ChecklistItemCreate,
    ChecklistItemRead,
    ChecklistItemUpdate,
    EndorsementRequestCreate,
    EndorsementRequestRead,
    EndorsementRequestUpdate,
    MemberResetLinkRead,
    NotificationItemRead,
    NotificationsFeedRead,
    OpportunityNoteCreate,
    OpportunityNoteRead,
    OpportunityRead,
    OpportunityWorkflowUpdate,
    OrgMemberCreate,
    OrgMemberInviteRead,
    OrgMemberRead,
    RoleUpdateRequest,
)
from app.services import audit, is_noise_payload

router = APIRouter()

ALLOWED_WORKFLOW_STATUSES = {
    "review",
    "approved",
    "apply",
    "drafting",
    "endorsement",
    "submitted",
    "won",
    "lost",
    "discarded",
}

PIPELINE_STAGES: list[tuple[str, str]] = [
    ("review", "En evaluación"),
    ("approved", "Aprobada / Formulación"),
    ("drafting", "En redacción"),
    ("endorsement", "Aval institucional"),
    ("submitted", "Postulada"),
    ("won", "Adjudicada"),
    ("lost", "No seleccionada"),
]

_MENTION_RE = re.compile(r"@([A-Za-z0-9._+-]{2,64}(?:@[A-Za-z0-9.-]+\.[A-Za-z]{2,})?)")


def _org_opp_scope(organization_id: str):
    return or_(Opportunity.organization_id == organization_id, Opportunity.organization_id.is_(None))


def _get_opp_or_404(db: Session, opportunity_id: str, organization: Organization) -> Opportunity:
    opp = db.scalar(
        select(Opportunity).where(Opportunity.id == opportunity_id, _org_opp_scope(organization.id))
    )
    if not opp or is_noise_payload(opp.title, opp.summary, opp.raw_text):
        raise HTTPException(status_code=404, detail="Opportunity not found")
    return opp


@router.patch("/opportunities/{opportunity_id}/workflow", response_model=OpportunityRead)
def update_opportunity_workflow(
    opportunity_id: str,
    payload: OpportunityWorkflowUpdate,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Opportunity:
    opp = _get_opp_or_404(db, opportunity_id, organization)
    data = payload.model_dump(exclude_unset=True)
    if "user_status" in data and data["user_status"] is not None:
        if data["user_status"] not in ALLOWED_WORKFLOW_STATUSES:
            raise HTTPException(status_code=422, detail="Invalid workflow user_status")
        opp.user_status = data["user_status"]
    if "assigned_to_user_id" in data:
        uid = data["assigned_to_user_id"]
        if uid:
            assignee = db.scalar(
                select(User).where(User.id == uid, User.organization_id == organization.id)
            )
            if not assignee:
                raise HTTPException(status_code=404, detail="Assignee user not found in organization")
        opp.assigned_to_user_id = uid
    if "lead_faculty_id" in data:
        fid = data["lead_faculty_id"]
        if fid and not db.get(Faculty, fid):
            raise HTTPException(status_code=404, detail="Faculty not found")
        opp.lead_faculty_id = fid
    if "awarded_amount" in data:
        opp.awarded_amount = data["awarded_amount"]

    audit(
        db,
        "update_opportunity_workflow",
        "opportunity",
        user,
        opp.id,
        metadata={k: str(v) if v is not None else None for k, v in data.items()},
    )
    db.commit()
    db.refresh(opp)
    return opp


@router.get("/pipeline/board")
def get_pipeline_board(
    faculty_id: str | None = None,
    assigned_to_user_id: str | None = None,
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    stmt = select(Opportunity).where(
        _org_opp_scope(organization.id),
        Opportunity.status != OpportunityStatus.archived.value,
    )
    if faculty_id:
        stmt = stmt.where(Opportunity.lead_faculty_id == faculty_id)
    if assigned_to_user_id:
        stmt = stmt.where(Opportunity.assigned_to_user_id == assigned_to_user_id)

    opps = list(db.scalars(stmt.order_by(Opportunity.close_date.asc().nullslast()).limit(250)))
    members = {
        u.id: u
        for u in db.scalars(select(User).where(User.organization_id == organization.id))
    }
    faculties = {
        f.id: f
        for f in db.scalars(select(Faculty).where(Faculty.organization_id == organization.id))
    }

    # Also compute checklist counts per opportunity
    opp_ids = [o.id for o in opps]
    checklist_counts: dict[str, tuple[int, int]] = {}
    if opp_ids:
        items = list(
            db.scalars(
                select(OpportunityChecklistItem).where(
                    OpportunityChecklistItem.organization_id == organization.id,
                    OpportunityChecklistItem.opportunity_id.in_(opp_ids),
                )
            )
        )
        for it in items:
            done, total = checklist_counts.get(it.opportunity_id, (0, 0))
            checklist_counts[it.opportunity_id] = (done + (1 if it.completed else 0), total + 1)

    buckets: dict[str, list[dict[str, Any]]] = {key: [] for key, _ in PIPELINE_STAGES}
    for opp in opps:
        if is_noise_payload(opp.title, opp.summary, opp.raw_text):
            continue
        stage = opp.user_status or "review"
        if stage == "apply":
            stage = "approved"
        elif stage == "discarded":
            stage = "lost"
        elif stage not in buckets:
            stage = "review"

        # Skip overflowing default review rows beyond 30 in Kanban view, keep tracked stages complete
        if stage == "review" and len(buckets["review"]) >= 30 and not (opp.assigned_to_user_id or opp.lead_faculty_id or opp.is_favorite):
            continue

        assignee = members.get(opp.assigned_to_user_id) if opp.assigned_to_user_id else None
        fac = faculties.get(opp.lead_faculty_id) if opp.lead_faculty_id else None
        done_c, total_c = checklist_counts.get(opp.id, (0, 0))
        buckets[stage].append(
            {
                "id": opp.id,
                "title": opp.title,
                "entity": opp.entity,
                "country": opp.country,
                "status": opp.status,
                "user_status": opp.user_status,
                "close_date": opp.close_date.isoformat() if opp.close_date else None,
                "funding_amount_raw": opp.funding_amount_raw,
                "funding_amount_value": opp.funding_amount_value,
                "awarded_amount": opp.awarded_amount,
                "assigned_to_user_id": opp.assigned_to_user_id,
                "assigned_to_name": assignee.name if assignee else None,
                "lead_faculty_id": opp.lead_faculty_id,
                "lead_faculty_name": fac.name if fac else None,
                "lead_faculty_color": fac.color if fac else None,
                "checklist_done": done_c,
                "checklist_total": total_c,
            }
        )

    columns = [
        {"stage": key, "label": label, "items": buckets[key], "count": len(buckets[key])}
        for key, label in PIPELINE_STAGES
    ]
    return {
        "columns": columns,
        "members": [{"id": u.id, "name": u.name, "email": u.email, "role": u.role} for u in members.values()],
        "faculties": [{"id": f.id, "key": f.key, "name": f.name, "color": f.color} for f in faculties.values()],
    }


@router.get("/opportunities/{opportunity_id}/checklist", response_model=list[ChecklistItemRead])
def list_checklist(
    opportunity_id: str,
    auto_seed: bool = True,
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> list[OpportunityChecklistItem]:
    opp = _get_opp_or_404(db, opportunity_id, organization)
    items = list(
        db.scalars(
            select(OpportunityChecklistItem)
            .where(
                OpportunityChecklistItem.opportunity_id == opp.id,
                OpportunityChecklistItem.organization_id == organization.id,
            )
            .order_by(OpportunityChecklistItem.created_at.asc())
        )
    )
    if not items and auto_seed:
        seed_labels: list[tuple[str, str]] = []
        for doc in opp.documents_required or []:
            text = (doc or "").strip()
            if text:
                seed_labels.append((text[:240], "document"))
        for req in opp.requirements or []:
            text = (req or "").strip()
            if text and all(text[:100].lower() != lbl.lower()[:100] for lbl, _ in seed_labels):
                seed_labels.append((text[:240], "requirement"))
        for label, category in seed_labels[:12]:
            it = OpportunityChecklistItem(
                organization_id=organization.id,
                opportunity_id=opp.id,
                label=label,
                category=category,
                completed=False,
            )
            db.add(it)
            items.append(it)
        if items:
            db.commit()
            for it in items:
                db.refresh(it)
    return items


@router.post("/opportunities/{opportunity_id}/checklist", response_model=ChecklistItemRead)
def create_checklist_item(
    opportunity_id: str,
    payload: ChecklistItemCreate,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OpportunityChecklistItem:
    opp = _get_opp_or_404(db, opportunity_id, organization)
    item = OpportunityChecklistItem(
        organization_id=organization.id,
        opportunity_id=opp.id,
        label=payload.label.strip(),
        category=payload.category,
        document_id=payload.document_id,
    )
    db.add(item)
    db.flush()
    audit(db, "create_checklist_item", "opportunity_checklist_item", user, item.id)
    db.commit()
    db.refresh(item)
    return item


@router.patch("/opportunities/{opportunity_id}/checklist/{item_id}", response_model=ChecklistItemRead)
def update_checklist_item(
    opportunity_id: str,
    item_id: str,
    payload: ChecklistItemUpdate,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OpportunityChecklistItem:
    item = db.scalar(
        select(OpportunityChecklistItem).where(
            OpportunityChecklistItem.id == item_id,
            OpportunityChecklistItem.opportunity_id == opportunity_id,
            OpportunityChecklistItem.organization_id == organization.id,
        )
    )
    if not item:
        raise HTTPException(status_code=404, detail="Checklist item not found")
    data = payload.model_dump(exclude_unset=True)
    for k, v in data.items():
        setattr(item, k, v)
    if "completed" in data:
        if item.completed:
            item.completed_by = user.id
            item.completed_at = datetime.now(UTC).replace(tzinfo=None)
        else:
            item.completed_by = None
            item.completed_at = None
    audit(db, "update_checklist_item", "opportunity_checklist_item", user, item.id)
    db.commit()
    db.refresh(item)
    return item


@router.delete("/opportunities/{opportunity_id}/checklist/{item_id}", status_code=204)
def delete_checklist_item(
    opportunity_id: str,
    item_id: str,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    item = db.scalar(
        select(OpportunityChecklistItem).where(
            OpportunityChecklistItem.id == item_id,
            OpportunityChecklistItem.opportunity_id == opportunity_id,
            OpportunityChecklistItem.organization_id == organization.id,
        )
    )
    if item:
        audit(db, "delete_checklist_item", "opportunity_checklist_item", user, item.id)
        db.delete(item)
        db.commit()


def _serialize_note(note: OpportunityNote, author: User | None) -> OpportunityNoteRead:
    return OpportunityNoteRead(
        id=note.id,
        organization_id=note.organization_id,
        opportunity_id=note.opportunity_id,
        author_user_id=note.author_user_id,
        author_name=author.name if author else "Usuario",
        author_email=author.email if author else "",
        content=note.content,
        mentions=note.mentions or [],
        created_at=note.created_at,
    )


@router.get("/opportunities/{opportunity_id}/notes", response_model=list[OpportunityNoteRead])
def list_notes(
    opportunity_id: str,
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> list[OpportunityNoteRead]:
    _get_opp_or_404(db, opportunity_id, organization)
    notes = list(
        db.scalars(
            select(OpportunityNote)
            .where(
                OpportunityNote.opportunity_id == opportunity_id,
                OpportunityNote.organization_id == organization.id,
            )
            .order_by(OpportunityNote.created_at.desc())
        )
    )
    authors = {
        u.id: u
        for u in db.scalars(select(User).where(User.organization_id == organization.id))
    }
    return [_serialize_note(n, authors.get(n.author_user_id)) for n in notes]


@router.post("/opportunities/{opportunity_id}/notes", response_model=OpportunityNoteRead)
def create_note(
    opportunity_id: str,
    payload: OpportunityNoteCreate,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OpportunityNoteRead:
    opp = _get_opp_or_404(db, opportunity_id, organization)
    mentions = list(dict.fromkeys(_MENTION_RE.findall(payload.content)))
    note = OpportunityNote(
        organization_id=organization.id,
        opportunity_id=opp.id,
        author_user_id=user.id,
        content=payload.content.strip(),
        mentions=mentions,
    )
    db.add(note)
    db.flush()

    if mentions:
        org_users = list(db.scalars(select(User).where(User.organization_id == organization.id)))
        notified_ids: set[str] = set()
        lower_mentions = {m.lower() for m in mentions}
        for candidate in org_users:
            if candidate.id == user.id or candidate.id in notified_ids:
                continue
            email_prefix = (candidate.email or "").split("@", 1)[0].lower()
            name_tokens = {t.lower() for t in re.findall(r"[A-Za-z0-9._-]+", candidate.name or "")}
            if email_prefix in lower_mentions or (name_tokens & lower_mentions):
                notified_ids.add(candidate.id)
                db.add(
                    Alert(
                        organization_id=organization.id,
                        opportunity_id=opp.id,
                        alert_type="mention",
                        channel="email",
                        recipient=candidate.email,
                        subject=f"{user.name} te mencionó en {opp.title[:80]}",
                        message=note.content[:500],
                        status="pending",
                    )
                )

    audit(db, "create_opportunity_note", "opportunity_note", user, note.id)
    db.commit()
    db.refresh(note)
    return _serialize_note(note, user)


@router.delete("/opportunities/{opportunity_id}/notes/{note_id}", status_code=204)
def delete_note(
    opportunity_id: str,
    note_id: str,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    note = db.scalar(
        select(OpportunityNote).where(
            OpportunityNote.id == note_id,
            OpportunityNote.opportunity_id == opportunity_id,
            OpportunityNote.organization_id == organization.id,
        )
    )
    if note:
        if note.author_user_id != user.id and user.role != "admin":
            raise HTTPException(status_code=403, detail="Only author or admin can delete note")
        audit(db, "delete_opportunity_note", "opportunity_note", user, note.id)
        db.delete(note)
        db.commit()


@router.get("/organizations/current/members", response_model=list[OrgMemberRead])
def list_org_members(
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> list[User]:
    return list(
        db.scalars(
            select(User)
            .where(User.organization_id == organization.id)
            .order_by(User.created_at.asc())
        )
    )


@router.patch("/organizations/current/members/{member_id}/role", response_model=OrgMemberRead)
def update_org_member_role(
    member_id: str,
    payload: RoleUpdateRequest,
    organization: Organization = Depends(get_current_organization),
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> User:
    member = db.scalar(
        select(User).where(User.id == member_id, User.organization_id == organization.id)
    )
    if not member:
        raise HTTPException(status_code=404, detail="Member not found")
    old_role = member.role
    member.role = payload.role
    audit(
        db,
        "update_member_role",
        "user",
        admin_user,
        member.id,
        metadata={"old_role": old_role, "new_role": payload.role},
    )
    db.commit()
    db.refresh(member)
    return member


def _member_reset_url(user: User) -> str:
    from app.core.config import get_settings
    from app.core.security import create_reset_token

    pca = 0
    if user.password_changed_at is not None:
        dt = user.password_changed_at
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        pca = int(dt.timestamp())
    token = create_reset_token(
        user.id,
        {"organization_id": user.organization_id, "password_changed_at": pca},
        scope="password_reset",
    )
    from app.core.frontend import password_reset_url

    return password_reset_url(token, get_settings().frontend_url)


@router.post("/organizations/current/members", response_model=OrgMemberInviteRead, status_code=201)
def create_org_member(
    payload: OrgMemberCreate,
    organization: Organization = Depends(get_current_organization),
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> OrgMemberInviteRead:
    import secrets

    from app.core.security import hash_password

    email_key = payload.email.strip().lower()
    existing = db.scalar(select(User).where(User.email == email_key))
    if existing:
        raise HTTPException(status_code=409, detail="Email already registered")

    temp_pw = payload.password or f"Cm-{secrets.token_urlsafe(10)}!"
    member = User(
        email=email_key,
        name=payload.name.strip(),
        password_hash=hash_password(temp_pw),
        role=payload.role,
        organization_id=organization.id,
    )
    db.add(member)
    db.flush()
    audit(
        db,
        "create_org_member",
        "user",
        admin_user,
        member.id,
        metadata={"role": member.role},
    )
    db.commit()
    db.refresh(member)
    return OrgMemberInviteRead(
        member=OrgMemberRead.model_validate(member),
        temp_password=temp_pw if not payload.password else None,
        reset_url=_member_reset_url(member),
    )


@router.post("/organizations/current/members/{member_id}/reset-link", response_model=MemberResetLinkRead)
def generate_member_reset_link(
    member_id: str,
    organization: Organization = Depends(get_current_organization),
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> MemberResetLinkRead:
    member = db.scalar(
        select(User).where(User.id == member_id, User.organization_id == organization.id)
    )
    if not member:
        raise HTTPException(status_code=404, detail="Member not found")
    url = _member_reset_url(member)
    audit(db, "generate_member_reset_link", "user", admin_user, member.id)
    db.commit()
    return MemberResetLinkRead(member_id=member.id, reset_url=url)


@router.delete("/organizations/current/members/{member_id}", status_code=204)
def delete_org_member(
    member_id: str,
    organization: Organization = Depends(get_current_organization),
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> None:
    if member_id == admin_user.id:
        raise HTTPException(status_code=400, detail="Cannot delete your own active account")
    member = db.scalar(
        select(User).where(User.id == member_id, User.organization_id == organization.id)
    )
    if not member:
        raise HTTPException(status_code=404, detail="Member not found")
    if member.role == "admin":
        admin_count = db.scalar(
            select(func.count(User.id)).where(
                User.organization_id == organization.id,
                User.role == "admin",
            )
        ) or 0
        if admin_count <= 1:
            raise HTTPException(status_code=400, detail="Cannot delete the last admin account")
    audit(db, "delete_org_member", "user", admin_user, member.id)
    db.delete(member)
    db.commit()


@router.get("/notifications", response_model=NotificationsFeedRead)
def list_in_app_notifications(
    limit: int = Query(default=20, ge=1, le=50),
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> NotificationsFeedRead:
    stmt = select(Alert).where(Alert.organization_id == organization.id)
    if user.role not in {"admin", "manager"}:
        stmt = stmt.where(Alert.recipient == user.email)
    rows = list(db.scalars(stmt.order_by(Alert.created_at.desc()).limit(limit)))
    unread_count = sum(1 for row in rows if row.status == "pending")
    return NotificationsFeedRead(
        unread_count=unread_count,
        items=[
            NotificationItemRead(
                id=row.id,
                alert_type=row.alert_type,
                subject=row.subject,
                message=row.message,
                opportunity_id=row.opportunity_id,
                status=row.status,
                created_at=row.created_at,
            )
            for row in rows
        ],
    )


@router.post("/notifications/{alert_id}/read")
def mark_notification_read(
    alert_id: str,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, bool]:
    alert = db.scalar(
        select(Alert).where(Alert.id == alert_id, Alert.organization_id == organization.id)
    )
    if not alert:
        raise HTTPException(status_code=404, detail="Notification not found")
    if user.role not in {"admin", "manager"} and alert.recipient != user.email:
        raise HTTPException(status_code=403, detail="Not allowed to modify this notification")
    alert.status = "read"
    db.commit()
    return {"ok": True}


def _serialize_endorsement(
    req: EndorsementRequest,
    opp_title: str,
    requester_name: str,
    faculty_name: str | None,
) -> EndorsementRequestRead:
    return EndorsementRequestRead(
        id=req.id,
        organization_id=req.organization_id,
        opportunity_id=req.opportunity_id,
        opportunity_title=opp_title,
        requester_user_id=req.requester_user_id,
        requester_name=requester_name,
        faculty_id=req.faculty_id,
        faculty_name=faculty_name,
        research_group=req.research_group,
        project_title=req.project_title,
        summary=req.summary,
        requested_amount=req.requested_amount,
        status=req.status,
        reviewer_notes=req.reviewer_notes,
        reviewed_by=req.reviewed_by,
        created_at=req.created_at,
        updated_at=req.updated_at,
    )


@router.get("/endorsements", response_model=list[EndorsementRequestRead])
def list_endorsements(
    status: str | None = None,
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> list[EndorsementRequestRead]:
    stmt = select(EndorsementRequest).where(EndorsementRequest.organization_id == organization.id)
    if status:
        stmt = stmt.where(EndorsementRequest.status == status)
    rows = list(db.scalars(stmt.order_by(EndorsementRequest.created_at.desc())))
    if not rows:
        return []
    opps = {
        o.id: o.title
        for o in db.scalars(
            select(Opportunity).where(Opportunity.id.in_([r.opportunity_id for r in rows]))
        )
    }
    users = {
        u.id: u.name
        for u in db.scalars(select(User).where(User.organization_id == organization.id))
    }
    faculties = {
        f.id: f.name
        for f in db.scalars(select(Faculty).where(Faculty.organization_id == organization.id))
    }
    return [
        _serialize_endorsement(
            r,
            opps.get(r.opportunity_id, ""),
            users.get(r.requester_user_id, "Investigador"),
            faculties.get(r.faculty_id) if r.faculty_id else None,
        )
        for r in rows
    ]


@router.post("/opportunities/{opportunity_id}/endorsements", response_model=EndorsementRequestRead)
def create_endorsement_request(
    opportunity_id: str,
    payload: EndorsementRequestCreate,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> EndorsementRequestRead:
    opp = _get_opp_or_404(db, opportunity_id, organization)
    fac_name: str | None = None
    if payload.faculty_id:
        fac = db.get(Faculty, payload.faculty_id)
        if not fac:
            raise HTTPException(status_code=404, detail="Faculty not found")
        fac_name = fac.name
    req = EndorsementRequest(
        organization_id=organization.id,
        opportunity_id=opp.id,
        requester_user_id=user.id,
        faculty_id=payload.faculty_id,
        research_group=payload.research_group.strip(),
        project_title=payload.project_title.strip(),
        summary=payload.summary.strip(),
        requested_amount=payload.requested_amount,
        status="pending",
    )
    db.add(req)
    db.flush()
    audit(db, "create_endorsement_request", "endorsement_request", user, req.id)
    db.commit()
    db.refresh(req)
    return _serialize_endorsement(req, opp.title, user.name, fac_name)


@router.patch("/endorsements/{request_id}", response_model=EndorsementRequestRead)
def review_endorsement_request(
    request_id: str,
    payload: EndorsementRequestUpdate,
    organization: Organization = Depends(get_current_organization),
    reviewer: User = Depends(require_roles("admin", "manager")),
    db: Session = Depends(get_db),
) -> EndorsementRequestRead:
    req = db.scalar(
        select(EndorsementRequest).where(
            EndorsementRequest.id == request_id,
            EndorsementRequest.organization_id == organization.id,
        )
    )
    if not req:
        raise HTTPException(status_code=404, detail="Endorsement request not found")
    if payload.status == "approved" and reviewer.role != "admin":
        raise HTTPException(
            status_code=403,
            detail="Only admins can grant final institutional endorsement; managers can grant faculty_approved",
        )
    req.status = payload.status
    req.reviewer_notes = payload.reviewer_notes
    req.reviewed_by = reviewer.id
    opp = db.get(Opportunity, req.opportunity_id)
    if payload.status in {"faculty_approved", "approved"}:
        if opp and opp.user_status in {"review", "apply", "approved", "drafting"}:
            opp.user_status = "endorsement"
        if opp and req.faculty_id and not opp.lead_faculty_id:
            opp.lead_faculty_id = req.faculty_id

    requester = db.get(User, req.requester_user_id)
    if requester and requester.email:
        db.add(
            Alert(
                organization_id=organization.id,
                opportunity_id=req.opportunity_id,
                faculty_id=req.faculty_id,
                alert_type="endorsement_update",
                channel="email",
                recipient=requester.email,
                subject=f"Actualización de aval ({payload.status}): {req.project_title[:70]}",
                message=(
                    f"Tu solicitud de aval para '{req.project_title}' pasó a estado '{payload.status}'. "
                    + (f"Observaciones: {payload.reviewer_notes}" if payload.reviewer_notes else "")
                ).strip(),
                status="pending",
            )
        )

    audit(
        db,
        "review_endorsement_request",
        "endorsement_request",
        reviewer,
        req.id,
        metadata={"status": payload.status},
    )
    db.commit()
    db.refresh(req)
    fac = db.get(Faculty, req.faculty_id) if req.faculty_id else None
    return _serialize_endorsement(
        req,
        opp.title if opp else "",
        requester.name if requester else "Investigador",
        fac.name if fac else None,
    )


@router.get("/endorsements/{request_id}/letter")
def download_endorsement_letter(
    request_id: str,
    format: str = Query(default="pdf", pattern="^(pdf|docx)$"),
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> Response:
    from app.services.doc_builder import build_endorsement_letter_docx, build_endorsement_letter_pdf

    req = db.scalar(
        select(EndorsementRequest).where(
            EndorsementRequest.id == request_id,
            EndorsementRequest.organization_id == organization.id,
        )
    )
    if not req:
        raise HTTPException(status_code=404, detail="Endorsement request not found")
    if req.status not in {"faculty_approved", "approved"}:
        raise HTTPException(
            status_code=400,
            detail="Endorsement letter is available only after faculty_approved or approved",
        )
    opp = db.get(Opportunity, req.opportunity_id)
    requester = db.get(User, req.requester_user_id)
    reviewer = db.get(User, req.reviewed_by) if req.reviewed_by else None
    fac = db.get(Faculty, req.faculty_id) if req.faculty_id else None

    if format == "docx":
        content = build_endorsement_letter_docx(
            req=req,
            opp=opp,
            org=organization,
            faculty_name=fac.name if fac else None,
            requester_name=requester.name if requester else "Investigador",
            reviewer_name=reviewer.name if reviewer else None,
        )
        return Response(
            content,
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={"Content-Disposition": f"attachment; filename=carta-aval-{req.id[:8]}.docx"},
        )

    content = build_endorsement_letter_pdf(
        req=req,
        opp=opp,
        org=organization,
        faculty_name=fac.name if fac else None,
        requester_name=requester.name if requester else "Investigador",
        reviewer_name=reviewer.name if reviewer else None,
    )
    return Response(
        content,
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename=carta-aval-{req.id[:8]}.pdf"},
    )


@router.get("/calendar/events", response_model=list[CalendarEventRead])
def list_calendar_events(
    month: str | None = Query(default=None, description="Month in YYYY-MM format"),
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> list[CalendarEventRead]:
    now = datetime.now(UTC).replace(tzinfo=None)
    if month:
        try:
            year_num, month_num = (int(p) for p in month.split("-", 1))
            month_start = datetime(year_num, month_num, 1)
        except Exception as exc:
            raise HTTPException(status_code=422, detail="month must be YYYY-MM") from exc
    else:
        month_start = datetime(now.year, now.month, 1)
    if month_start.month == 12:
        month_end = datetime(month_start.year + 1, 1, 1)
    else:
        month_end = datetime(month_start.year, month_start.month + 1, 1)

    opps = list(
        db.scalars(
            select(Opportunity)
            .where(
                _org_opp_scope(organization.id),
                Opportunity.status != OpportunityStatus.archived.value,
                Opportunity.close_date.is_not(None),
                Opportunity.close_date >= month_start,
                Opportunity.close_date < month_end,
            )
            .order_by(Opportunity.close_date.asc())
        )
    )
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    events: list[CalendarEventRead] = []
    for opp in opps:
        if not opp.close_date or is_noise_payload(opp.title, opp.summary, opp.raw_text):
            continue
        days_to_close = (opp.close_date - today_start).days
        if days_to_close < 0:
            urgency = "closed"
        elif days_to_close <= 7:
            urgency = "critical"
        elif days_to_close <= 15:
            urgency = "soon"
        else:
            urgency = "upcoming"
        events.append(
            CalendarEventRead(
                opportunity_id=opp.id,
                title=opp.title,
                entity=opp.entity,
                country=opp.country,
                status=opp.status,
                user_status=opp.user_status,
                close_date=opp.close_date,
                days_to_close=days_to_close,
                urgency=urgency,
                funding_amount_raw=opp.funding_amount_raw,
                funding_amount_value=opp.funding_amount_value,
                official_url=opp.official_url,
            )
        )
    return events
