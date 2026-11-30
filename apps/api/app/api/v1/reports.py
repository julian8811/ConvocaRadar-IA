from datetime import UTC, datetime, timedelta
import secrets

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.api.deps import get_current_organization, get_current_user
from app.core.storage import delete_object, put_bytes, read_bytes
from app.db.session import get_db
from app.models import (
    Faculty,
    Opportunity,
    OpportunityAxisMatch,
    OpportunityStatus,
    Organization,
    Report,
    ReportShareLink,
    User,
)
from app.schemas import (
    FacultyBulletinRequest,
    FacultyBulletinResult,
    ReportCreate,
    ReportRead,
    ReportShareLinkCreate,
    ReportShareLinkRead,
)
from app.services import (
    audit,
    build_opportunity_query,
    export_csv,
    export_pdf,
    export_xlsx,
    generate_report_html,
)
from app.services.alerts import confirmed_match_filter

router = APIRouter()
public_router = APIRouter()

# Max opportunities included in a report. Must cover the whole open
# catalog (hundreds) instead of truncating it.
REPORT_MAX_ITEMS = 5000


def _report_opportunities(db: Session, report: Report) -> list[Opportunity]:
    filters = report.filters or {}
    stmt = build_opportunity_query(
        report.organization_id,
        country=filters.get("country") or None,
        category=filters.get("category") or None,
        status=OpportunityStatus.open.value,
        source_id=filters.get("source_id") or None,
        priority=filters.get("priority") or None,
        search=filters.get("search") or None,
    )
    return list(db.scalars(stmt.limit(REPORT_MAX_ITEMS)))


def _safe_report_name(title: str, *, prefix: str = "reporte-convocatorias") -> str:
    """Generate a safe filename. Uses a date-based format by default."""
    from datetime import date as _date

    today = _date.today().strftime("%Y-%m-%d")
    return f"{prefix}-{today}"


# Report format -> (media type, file extension) used when serving a download.
_REPORT_DOWNLOAD_TYPES: dict[str, tuple[str, str]] = {
    "csv": ("text/csv; charset=utf-8", "csv"),
    "xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx"),
    "pdf": ("application/pdf", "pdf"),
    "html": ("text/html; charset=utf-8", "html"),
}


def _store_report_artifact(
    db: Session, report: Report, content: bytes, media_type: str, extension: str
) -> None:
    key = f"reports/{report.organization_id}/{report.id}/{_safe_report_name(report.title)}.{extension}"
    stored = put_bytes(key, content, media_type)
    report.file_path = stored.storage_path
    db.commit()


@router.get("/reports", response_model=list[ReportRead])
def list_reports(
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> list[Report]:
    return list(
        db.scalars(
            select(Report)
            .where(Report.organization_id == organization.id)
            .order_by(Report.created_at.desc())
        )
    )


@router.post("/reports", response_model=ReportRead)
def create_report(
    payload: ReportCreate,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Report:
    filters = payload.filters or {}
    stmt = build_opportunity_query(
        organization.id,
        country=filters.get("country") or None,
        category=filters.get("category") or None,
        status=OpportunityStatus.open.value,
        source_id=filters.get("source_id") or None,
        priority=filters.get("priority") or None,
        search=filters.get("search") or None,
    )
    opportunities = list(db.scalars(stmt.limit(REPORT_MAX_ITEMS)))
    html = generate_report_html(payload.title, organization, opportunities)
    report = Report(
        organization_id=organization.id,
        title=payload.title,
        report_type=payload.report_type,
        format=payload.format,
        html_content=html,
        filters=payload.filters,
        generated_by=user.id,
    )
    db.add(report)
    db.flush()
    audit(db, "create_report", "report", user, report.id)
    db.commit()
    db.refresh(report)
    return report


@router.get("/reports/{report_id}", response_model=ReportRead)
def get_report(
    report_id: str,
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> Report:
    report = db.scalar(
        select(Report).where(Report.id == report_id, Report.organization_id == organization.id)
    )
    if not report:
        raise HTTPException(status_code=404, detail="Report not found")
    return report


@router.delete("/reports/{report_id}", status_code=204)
def delete_report(
    report_id: str,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    report = db.scalar(
        select(Report).where(Report.id == report_id, Report.organization_id == organization.id)
    )
    if report:
        if report.file_path:
            delete_object(report.file_path)
        # report_share_links.report_id is a plain foreign key (no ON DELETE
        # CASCADE), so deleting a report that was ever shared raised an
        # IntegrityError and the API answered 500 "Internal server error".
        # Remove the dependants first: a deleted report must not leave live
        # public share URLs pointing at nothing.
        db.execute(delete(ReportShareLink).where(ReportShareLink.report_id == report.id))
        audit(db, "delete_report", "report", user, report.id)
        db.delete(report)
        db.commit()


@router.post("/reports/{report_id}/regenerate", response_model=ReportRead)
def regenerate_report(
    report_id: str,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Report:
    report = db.scalar(
        select(Report).where(Report.id == report_id, Report.organization_id == organization.id)
    )
    if not report:
        raise HTTPException(status_code=404, detail="Report not found")
    opportunities = _report_opportunities(db, report)
    report.html_content = generate_report_html(report.title, organization, opportunities)
    if report.file_path:
        delete_object(report.file_path)
        report.file_path = None
    audit(db, "regenerate_report", "report", user, report.id)
    db.commit()
    db.refresh(report)
    return report


@router.get("/reports/{report_id}/download")
def download_report(
    report_id: str,
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> Response:
    report = db.scalar(
        select(Report).where(Report.id == report_id, Report.organization_id == organization.id)
    )
    if not report:
        raise HTTPException(status_code=404, detail="Report not found")
    safe_name = _safe_report_name(report.title)
    media_type, extension = _REPORT_DOWNLOAD_TYPES.get(
        report.format, _REPORT_DOWNLOAD_TYPES["html"]
    )
    # Serve the artifact the report already owns. Regenerating a full-catalogue
    # PDF costs ~46 s (24 s of HTML plus ~22 s of Playwright rendering) and any
    # request slower than the proxy timeout died with "socket hang up", while
    # the stored bytes are exactly what the previous download produced.
    # ``regenerate_report`` clears ``file_path``, so a stale artifact is never
    # served after the report content changes.
    if report.file_path:
        try:
            stored = read_bytes(report.file_path)
        except Exception:
            stored = b""
        if stored:
            return Response(
                stored,
                media_type=media_type,
                headers={"Content-Disposition": f"attachment; filename={safe_name}.{extension}"},
            )
    if report.format == "csv":
        opportunities = _report_opportunities(db, report)
        content = export_csv(opportunities)
        _store_report_artifact(db, report, content.encode("utf-8"), "text/csv", "csv")
        return Response(
            content,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f"attachment; filename={safe_name}.csv"},
        )
    if report.format == "xlsx":
        opportunities = _report_opportunities(db, report)
        content = export_xlsx(opportunities)
        _store_report_artifact(
            db,
            report,
            content,
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "xlsx",
        )
        return Response(
            content,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f"attachment; filename={safe_name}.xlsx"},
        )
    if report.format == "pdf":
        opportunities = _report_opportunities(db, report)
        content = export_pdf(report.title, organization, opportunities)
        _store_report_artifact(db, report, content, "application/pdf", "pdf")
        return Response(
            content,
            media_type="application/pdf",
            headers={"Content-Disposition": f"attachment; filename={safe_name}.pdf"},
        )
    _store_report_artifact(db, report, report.html_content.encode("utf-8"), "text/html", "html")
    return Response(
        report.html_content,
        media_type="text/html; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename={safe_name}.html"},
    )


def _serialize_share_link(link: ReportShareLink) -> ReportShareLinkRead:
    return ReportShareLinkRead(
        id=link.id,
        organization_id=link.organization_id,
        report_id=link.report_id,
        token=link.token,
        label=link.label or "",
        expires_at=link.expires_at,
        revoked=bool(link.revoked),
        view_count=int(link.view_count or 0),
        last_viewed_at=link.last_viewed_at,
        created_at=link.created_at,
        share_path=f"/api/v1/public/reports/{link.token}",
    )


@router.post("/reports/faculty-bulletin", response_model=FacultyBulletinResult, status_code=201)
def create_faculty_bulletin(
    payload: FacultyBulletinRequest,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> FacultyBulletinResult:
    faculty = db.scalar(
        select(Faculty).where(
            Faculty.id == payload.faculty_id,
        )
    )
    if not faculty:
        raise HTTPException(status_code=404, detail="Faculty not found")

    matched_opp_ids = list(
        db.scalars(
            select(OpportunityAxisMatch.opportunity_id)
            .where(
                OpportunityAxisMatch.organization_id == organization.id,
                OpportunityAxisMatch.faculty_id == faculty.id,
                # S1/S4: el boletín sólo se arma con matches confirmados; una
                # sugerencia no es una clasificación.
                confirmed_match_filter(),
            )
            .order_by(OpportunityAxisMatch.final_score.desc())
            .limit(payload.limit * 2)
        )
    )
    unique_ids = list(dict.fromkeys(matched_opp_ids))

    if unique_ids:
        opportunities = list(
            db.scalars(
                select(Opportunity)
                .where(
                    Opportunity.id.in_(unique_ids),
                    Opportunity.status != OpportunityStatus.closed.value,
                )
                .limit(payload.limit)
            )
        )
    else:
        # Sin matches confirmados no hay nada que publicar. El antiguo fallback
        # al catálogo abierto armaba un boletín que ninguna clasificación
        # respaldaba (S1), así que el boletín sale vacío en lugar de inventado.
        opportunities = []

    title = (payload.title or "").strip() or f"Boletín de Convocatorias — {faculty.name}"
    html_content = generate_report_html(title, organization, opportunities)
    report = Report(
        organization_id=organization.id,
        title=title,
        filters={"faculty_id": faculty.id, "faculty_name": faculty.name},
        format="html",
        html_content=html_content,
    )
    db.add(report)
    db.flush()

    share_read: ReportShareLinkRead | None = None
    if payload.create_share_link:
        expires_at = (
            datetime.now(UTC).replace(tzinfo=None) + timedelta(days=payload.expires_in_days)
            if payload.expires_in_days
            else None
        )
        link = ReportShareLink(
            organization_id=organization.id,
            report_id=report.id,
            created_by=user.id,
            token=secrets.token_urlsafe(24),
            label=f"Boletín {faculty.name}",
            expires_at=expires_at,
        )
        db.add(link)
        db.flush()
        share_read = _serialize_share_link(link)

    audit(db, "create_faculty_bulletin", "report", user, report.id)
    db.commit()
    if share_read is not None:
        # Ensure created_at populated after commit
        persisted_link = db.scalar(
            select(ReportShareLink).where(ReportShareLink.token == share_read.token)
        )
        if persisted_link:
            share_read = _serialize_share_link(persisted_link)

    return FacultyBulletinResult(
        report_id=report.id,
        title=report.title,
        faculty_id=faculty.id,
        faculty_name=faculty.name,
        opportunity_count=len(opportunities),
        share_link=share_read,
    )


@router.get("/reports/{report_id}/share-links", response_model=list[ReportShareLinkRead])
def list_report_share_links(
    report_id: str,
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> list[ReportShareLinkRead]:
    report = db.scalar(
        select(Report).where(Report.id == report_id, Report.organization_id == organization.id)
    )
    if not report:
        raise HTTPException(status_code=404, detail="Report not found")
    links = list(
        db.scalars(
            select(ReportShareLink)
            .where(
                ReportShareLink.report_id == report.id,
                ReportShareLink.organization_id == organization.id,
            )
            .order_by(ReportShareLink.created_at.desc())
        )
    )
    return [_serialize_share_link(link) for link in links]


@router.post(
    "/reports/{report_id}/share-links", response_model=ReportShareLinkRead, status_code=201
)
def create_report_share_link(
    report_id: str,
    payload: ReportShareLinkCreate | None = None,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ReportShareLinkRead:
    report = db.scalar(
        select(Report).where(Report.id == report_id, Report.organization_id == organization.id)
    )
    if not report:
        raise HTTPException(status_code=404, detail="Report not found")
    req = payload or ReportShareLinkCreate()
    expires_at = (
        datetime.now(UTC).replace(tzinfo=None) + timedelta(days=req.expires_in_days)
        if req.expires_in_days
        else None
    )
    link = ReportShareLink(
        organization_id=organization.id,
        report_id=report.id,
        created_by=user.id,
        token=secrets.token_urlsafe(24),
        label=req.label or report.title[:120],
        expires_at=expires_at,
    )
    db.add(link)
    db.flush()
    audit(db, "create_report_share_link", "report_share_link", user, link.id)
    db.commit()
    db.refresh(link)
    return _serialize_share_link(link)


@router.delete("/reports/share-links/{link_id}", status_code=204)
def revoke_report_share_link(
    link_id: str,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    link = db.scalar(
        select(ReportShareLink).where(
            ReportShareLink.id == link_id,
            ReportShareLink.organization_id == organization.id,
        )
    )
    if not link:
        raise HTTPException(status_code=404, detail="Share link not found")
    link.revoked = True
    audit(db, "revoke_report_share_link", "report_share_link", user, link.id)
    db.commit()


@public_router.get("/public/reports/{token}")
def view_public_shared_report(
    token: str,
    db: Session = Depends(get_db),
) -> Response:
    link = db.scalar(select(ReportShareLink).where(ReportShareLink.token == token))
    if not link or link.revoked:
        raise HTTPException(status_code=404, detail="Shared report not found")

    if link.expires_at is not None:
        exp = link.expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=UTC)
        if exp <= datetime.now(UTC):
            raise HTTPException(status_code=410, detail="Shared report link has expired")

    report = db.get(Report, link.report_id)
    if not report:
        raise HTTPException(status_code=404, detail="Report not found")

    link.view_count = int(link.view_count or 0) + 1
    link.last_viewed_at = datetime.now(UTC).replace(tzinfo=None)
    db.commit()

    return Response(
        report.html_content or "",
        media_type="text/html; charset=utf-8",
    )
