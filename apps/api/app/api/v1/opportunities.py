import hashlib
from datetime import UTC, datetime
from pathlib import Path

from typing import cast
from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_current_organization, get_current_profile, get_current_user
from app.core.config import get_settings
from app.core.storage import delete_object, put_bytes, read_bytes
from app.db.session import get_db
from app.models import (
    Faculty,
    InstitutionalAxis,
    Opportunity,
    OpportunityAxisMatch,
    OpportunityDocument,
    OpportunityRevision,
    OpportunityScore,
    Organization,
    OrganizationProfile,
    User,
)
from app.schemas import (
    OpportunityCompareItem,
    OpportunityCreate,
    OpportunityDocumentRead,
    OpportunityList,
    OpportunityMatchRead,
    OpportunityRead,
    OpportunityRevisionRead,
    OpportunitySemanticList,
    OpportunitySemanticMatch,
    OpportunityUpdate,
    QuickCaptureRequest,
    ScoreRead,
)
from app.services import (
    audit,
    build_opportunity_query,
    calculate_score,
    count_query,
    export_csv,
    export_xlsx,
    is_noise_payload,
    reanalyze_opportunity,
    semantic_search_opportunities,
    upsert_opportunity_embedding,
)

router = APIRouter()

ALLOWED_UPLOAD_TYPES = {
    "application/pdf",
    "text/html",
    "text/plain",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


def _opportunity_scope(organization_id: str):
    return (Opportunity.organization_id == organization_id) | (
        Opportunity.organization_id.is_(None)
    )


def _get_opportunity_for_org(
    db: Session, opportunity_id: str, organization: Organization
) -> Opportunity:
    opportunity = db.scalar(
        select(Opportunity).where(
            Opportunity.id == opportunity_id, _opportunity_scope(organization.id)
        )
    )
    if not opportunity:
        raise HTTPException(status_code=404, detail="Opportunity not found")
    if is_noise_payload(opportunity.title, opportunity.summary, opportunity.raw_text):
        raise HTTPException(status_code=404, detail="Opportunity not found")
    return opportunity


def _get_document_for_org(
    db: Session, document_id: str, organization: Organization
) -> OpportunityDocument:
    document = db.scalar(
        select(OpportunityDocument)
        .join(Opportunity, Opportunity.id == OpportunityDocument.opportunity_id)
        .where(OpportunityDocument.id == document_id, _opportunity_scope(organization.id))
    )
    if not document:
        raise HTTPException(status_code=404, detail="Document not found")
    return document


@router.get("/opportunities", response_model=OpportunityList)
def list_opportunities(
    country: str | None = None,
    category: str | None = None,
    status: str | None = None,
    source_id: str | None = None,
    priority: str | None = None,
    search: str | None = None,
    close_date_from: str | None = None,
    close_date_to: str | None = None,
    min_amount: float | None = None,
    max_amount: float | None = None,
    faculty: str | None = None,
    axis: str | None = None,
    min_match_score: float | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    include_closed: bool = Query(
        default=False, description="Include closed opportunities (past close_date)"
    ),
    include_no_url: bool = Query(
        default=False, description="Include opportunities without official_url"
    ),
    verified_only: bool = Query(
        default=False,
        description="Solo convocatorias con plazo conocido y confianza > 0.3",
    ),
    sector: str | None = None,
    user_status: str | None = None,
    assigned_to_user_id: str | None = None,
    only_favorites: bool = False,
    only_with_amount: bool = False,
    closing_within_days: int | None = None,
    sort_by: str | None = None,
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> OpportunityList:
    stmt = build_opportunity_query(
        organization.id,
        country=country,
        category=category,
        status=status,
        source_id=source_id,
        priority=priority,
        search=search,
        close_date_from=close_date_from,
        close_date_to=close_date_to,
        min_amount=min_amount,
        max_amount=max_amount,
        faculty=faculty,
        axis=axis,
        min_match_score=min_match_score,
        exclude_closed=not include_closed,
        exclude_no_url=not include_no_url,
        verified_only=verified_only,
        sector=sector,
        user_status=user_status,
        assigned_to_user_id=assigned_to_user_id,
        only_favorites=only_favorites,
        only_with_amount=only_with_amount,
        closing_within_days=closing_within_days,
        sort_by=sort_by,
    )
    total = count_query(db, stmt)
    items = list(db.scalars(stmt.offset((page - 1) * page_size).limit(page_size)))
    # FastAPI serializa igual; el cast documenta que las filas ORM se leen
    # con `from_attributes` en el response_model.
    return OpportunityList(
        items=cast("list[OpportunityRead]", items), total=total, page=page, page_size=page_size
    )


@router.get("/opportunities/semantic-search", response_model=OpportunitySemanticList)
async def semantic_search(
    query: str = Query(min_length=2),
    limit: int = Query(default=10, ge=1, le=25),
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> OpportunitySemanticList:
    matches = await semantic_search_opportunities(db, organization.id, query, limit=limit)
    return OpportunitySemanticList(
        query=query,
        items=cast(
            "list[OpportunitySemanticMatch]",
            [
                {"opportunity": opportunity, "similarity": similarity}
                for opportunity, similarity in matches
            ],
        ),
    )


@router.get("/opportunities/export")
def export_opportunities(
    format: str = Query(default="csv", pattern="^(csv|xlsx)$"),
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    """Export all opportunities visible to the organization as CSV or XLSX.

    Returns a downloadable file with columns: title, entity, country, status,
    close_date, funding_amount, official_url.
    """
    scope = _opportunity_scope(organization.id)
    opportunities = list(
        db.scalars(select(Opportunity).where(scope).order_by(Opportunity.created_at.desc()))
    )

    if format == "xlsx":
        content = export_xlsx(opportunities)
        return Response(
            content,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={
                "Content-Disposition": f"attachment; filename=convocatorias_{datetime.now(UTC).date().isoformat()}.xlsx"
            },
        )
    content = export_csv(opportunities)
    return Response(
        content,
        media_type="text/csv",
        headers={
            "Content-Disposition": f"attachment; filename=convocatorias_{datetime.now(UTC).date().isoformat()}.csv"
        },
    )


def _ics_escape(value: str) -> str:
    return (
        (value or "")
        .replace("\\", "\\\\")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
        .replace(",", "\\,")
        .replace(";", "\\;")
    )


def _build_ics_calendar(opportunities: list[Opportunity], *, cal_name: str) -> str:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//ConvocaRadar//Observatorio de Convocatorias//ES",
        "CALSCALE:GREGORIAN",
        f"X-WR-CALNAME:{_ics_escape(cal_name)}",
    ]
    for opp in opportunities:
        if opp.close_date is None:
            continue
        day_str = opp.close_date.strftime("%Y%m%d")
        next_day_str = (
            datetime(opp.close_date.year, opp.close_date.month, opp.close_date.day)
            .fromordinal(opp.close_date.toordinal() + 1)
            .strftime("%Y%m%d")
        )
        desc_parts = [
            f"Entidad: {opp.entity} ({opp.country})",
            f"Monto: {opp.funding_amount_raw or 'Por validar'}",
            opp.summary or "",
            f"URL: {opp.official_url}" if opp.official_url else "",
        ]
        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:convocaradar-{opp.id}@colmayor.edu.co",
                f"DTSTAMP:{stamp}",
                f"DTSTART;VALUE=DATE:{day_str}",
                f"DTEND;VALUE=DATE:{next_day_str}",
                f"SUMMARY:{_ics_escape('Cierre: ' + opp.title)}",
                f"DESCRIPTION:{_ics_escape(' | '.join(p for p in desc_parts if p))}",
                f"URL:{opp.official_url or ''}",
                "BEGIN:VALARM",
                "ACTION:DISPLAY",
                "TRIGGER:-P15D",
                "DESCRIPTION:Faltan 15 días para el cierre de la convocatoria",
                "END:VALARM",
                "BEGIN:VALARM",
                "ACTION:DISPLAY",
                "TRIGGER:-P7D",
                "DESCRIPTION:Faltan 7 días para el cierre de la convocatoria",
                "END:VALARM",
                "BEGIN:VALARM",
                "ACTION:DISPLAY",
                "TRIGGER:-P3D",
                "DESCRIPTION:Faltan 3 días para el cierre de la convocatoria",
                "END:VALARM",
                "END:VEVENT",
            ]
        )
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


def _match_read(
    match: OpportunityAxisMatch, faculty: Faculty, axis: InstitutionalAxis
) -> OpportunityMatchRead:
    return OpportunityMatchRead(
        id=match.id,
        opportunity_id=match.opportunity_id,
        faculty_id=match.faculty_id,
        faculty_key=faculty.key,
        faculty_name=faculty.name,
        faculty_color=faculty.color,
        axis_id=match.axis_id,
        axis_key=axis.key,
        axis_label=axis.label,
        embedding_score=match.embedding_score,
        llm_score=match.llm_score,
        final_score=match.final_score,
        reasons=match.reasons or [],
        status=match.status,
        verified_by=match.verified_by,
        created_at=match.created_at,
    )


def _load_matches_for_opp(
    db: Session, opportunity_id: str, organization_id: str
) -> list[OpportunityMatchRead]:
    rows = db.execute(
        select(OpportunityAxisMatch, Faculty, InstitutionalAxis)
        .join(Faculty, Faculty.id == OpportunityAxisMatch.faculty_id)
        .join(InstitutionalAxis, InstitutionalAxis.id == OpportunityAxisMatch.axis_id)
        .where(
            OpportunityAxisMatch.opportunity_id == opportunity_id,
            OpportunityAxisMatch.organization_id == organization_id,
        )
        .order_by(OpportunityAxisMatch.final_score.desc())
    ).all()
    return [_match_read(match, faculty, axis) for match, faculty, axis in rows]


def _get_match_for_org(
    db: Session, opportunity_id: str, match_id: str, organization: Organization
) -> tuple[OpportunityAxisMatch, Faculty, InstitutionalAxis]:
    """Match de esa convocatoria y de la organización del llamante.

    Un match de otra organización, o pegado a otra convocatoria, responde 404
    igual que un id inventado: el endpoint nunca delata que la fila existe
    (403 sería una fuga entre tenants, como en los vecinos de este módulo).

    El join es el mismo que usa ``GET /opportunities/{id}/matches`` para que
    el match devuelto tenga exactamente la misma forma que en el listado.
    """
    _get_opportunity_for_org(db, opportunity_id, organization)
    row = db.execute(
        select(OpportunityAxisMatch, Faculty, InstitutionalAxis)
        .join(Faculty, Faculty.id == OpportunityAxisMatch.faculty_id)
        .join(InstitutionalAxis, InstitutionalAxis.id == OpportunityAxisMatch.axis_id)
        .where(
            OpportunityAxisMatch.id == match_id,
            OpportunityAxisMatch.opportunity_id == opportunity_id,
            OpportunityAxisMatch.organization_id == organization.id,
        )
    ).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Match not found")
    return cast("tuple[OpportunityAxisMatch, Faculty, InstitutionalAxis]", tuple(row))


def _decide_match(
    db: Session,
    opportunity_id: str,
    match_id: str,
    organization: Organization,
    user: User,
    *,
    status: str,
    audit_action: str,
) -> OpportunityMatchRead:
    """Mueve un match a ``status`` y deja rastro de quién decidió.

    Si el match ya está en ese estado es un no-op: se responde igual con el
    match tal como está, sin reescribir ``verified_by`` ni duplicar la entrada
    de auditoría (el estado ya estaba decidido por una persona).
    """
    match, faculty, axis = _get_match_for_org(db, opportunity_id, match_id, organization)
    if match.status == status:
        return _match_read(match, faculty, axis)
    previous_status = match.status
    match.status = status
    match.verified_by = user.id
    audit(
        db,
        audit_action,
        "opportunity_axis_match",
        user,
        match.id,
        metadata={
            "opportunity_id": opportunity_id,
            "previous_status": previous_status,
            "status": status,
        },
    )
    db.commit()
    db.refresh(match)
    return _match_read(match, faculty, axis)


@router.get("/opportunities/compare", response_model=list[OpportunityCompareItem])
def compare_opportunities(
    ids: str = Query(min_length=1, description="Comma-separated opportunity IDs (max 4)"),
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> list[OpportunityCompareItem]:
    raw_ids = [item.strip() for item in ids.split(",") if item.strip()]
    unique_ids = list(dict.fromkeys(raw_ids))[:4]
    out: list[OpportunityCompareItem] = []
    for oid in unique_ids:
        opp = _get_opportunity_for_org(db, oid, organization)
        latest_score = db.scalar(
            select(OpportunityScore)
            .where(
                OpportunityScore.opportunity_id == opp.id,
                OpportunityScore.organization_id == organization.id,
            )
            .order_by(OpportunityScore.calculated_at.desc())
        )
        matches = _load_matches_for_opp(db, opp.id, organization.id)
        out.append(
            OpportunityCompareItem(
                opportunity=cast("OpportunityRead", opp),
                latest_score=cast("ScoreRead | None", latest_score),
                matches=matches,
            )
        )
    return out


@router.get("/opportunities/calendar.ics")
def download_opportunities_ics(
    country: str | None = None,
    faculty: str | None = None,
    sector: str | None = None,
    closing_within_days: int | None = None,
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> Response:
    stmt = build_opportunity_query(
        organization.id,
        country=country,
        faculty=faculty,
        sector=sector,
        closing_within_days=closing_within_days,
    ).where(Opportunity.close_date.is_not(None))
    opportunities = list(db.scalars(stmt.limit(200)))
    ics = _build_ics_calendar(opportunities, cal_name=f"ConvocaRadar - {organization.name}")
    return Response(
        ics,
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=convocaradar-cierres.ics"},
    )


@router.post("/opportunities/quick-capture", response_model=OpportunityRead, status_code=201)
async def quick_capture_opportunity(
    payload: QuickCaptureRequest,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Opportunity:
    """Pillar 4: capture an external call from URL and/or pasted text, extract, score, and match."""
    import re as _re
    from urllib.parse import urlparse

    import httpx
    from selectolax.lexbor import LexborHTMLParser as HTMLParser

    from app.services.decision_ai import extract_pdf_text_bytes
    from app.services.opportunity import create_heuristic_extraction, create_opportunity
    from app.services.validation import is_public_http_url

    clean_url = (payload.url or "").strip() or None
    fetched_title = ""
    fetched_text = ""

    if clean_url:
        if not is_public_http_url(clean_url):
            raise HTTPException(
                status_code=400, detail="Quick capture URL must be a valid public HTTP(S) URL"
            )
        if not (payload.raw_text or "").strip():
            try:
                async with httpx.AsyncClient(
                    timeout=12.0,
                    follow_redirects=True,
                    headers={"User-Agent": "ConvocaRadar-QuickCapture/1.0"},
                ) as client:
                    resp = await client.get(clean_url)
                    resp.raise_for_status()
                    ctype = (resp.headers.get("content-type") or "").lower()
                    if "pdf" in ctype or resp.content[:4] == b"%PDF":
                        fetched_text = extract_pdf_text_bytes(resp.content)
                    else:
                        tree = HTMLParser(resp.text)
                        title_node = tree.css_first("h1") or tree.css_first("title")
                        if title_node:
                            fetched_title = _re.sub(
                                r"\s+", " ", title_node.text(strip=True) or ""
                            ).strip()
                        for tag in tree.css("script, style, nav, footer, noscript"):
                            tag.decompose()
                        body = tree.css_first("main") or tree.css_first("article") or tree.body
                        if body:
                            fetched_text = _re.sub(
                                r"\s+", " ", body.text(separator=" ", strip=True) or ""
                            ).strip()
            except Exception as exc:
                if not (payload.title or "").strip():
                    raise HTTPException(
                        status_code=502,
                        detail=f"Could not fetch URL for quick capture: {exc.__class__.__name__}",
                    )

    combined_text = "\n\n".join(
        chunk.strip()
        for chunk in [payload.title or fetched_title, payload.raw_text or "", fetched_text]
        if chunk and chunk.strip()
    )
    if not combined_text:
        raise HTTPException(status_code=400, detail="Provide at least a public URL or call text")

    extracted = create_heuristic_extraction(combined_text)
    inferred_host = (
        urlparse(clean_url).hostname or "Captura manual" if clean_url else "Captura manual"
    )
    resolved_title = (
        (payload.title or "").strip()
        or str(extracted.get("title") or "").strip()
        or fetched_title
        or f"Convocatoria capturada ({inferred_host})"
    )[:280]
    resolved_entity = (
        (payload.entity or "").strip()
        or str(extracted.get("entity") or "").strip()
        or inferred_host
    )[:180]
    resolved_summary = str(extracted.get("summary") or combined_text[:450]).strip()
    raw_funding = extracted.get("funding_amount_value")
    funding_val = float(raw_funding) if isinstance(raw_funding, (int, float)) else None

    opp_data = OpportunityCreate(
        title=resolved_title,
        entity=resolved_entity,
        country=(payload.country or str(extracted.get("country") or "Colombia")).strip(),
        categories=[
            c
            for c in [(payload.category or str(extracted.get("category") or "general")).strip()]
            if c
        ],
        topics=list(extracted.get("topics") or []),  # type: ignore[arg-type]
        description=combined_text[:4000],
        summary=resolved_summary,
        raw_text=combined_text[:15000],
        official_url=clean_url,
        funding_amount_value=funding_val,
        funding_amount_currency=extracted.get("funding_amount_currency"),  # type: ignore[arg-type]
        funding_amount_raw=extracted.get("funding_amount_raw"),  # type: ignore[arg-type]
        eligible_applicants=list(extracted.get("eligible_applicants") or []),  # type: ignore[arg-type]
        requirements=list(extracted.get("requirements") or []),  # type: ignore[arg-type]
        documents_required=list(extracted.get("documents_required") or []),  # type: ignore[arg-type]
        evaluation_criteria=list(extracted.get("evaluation_criteria") or []),  # type: ignore[arg-type]
        restrictions=list(extracted.get("restrictions") or []),  # type: ignore[arg-type]
        language="es",
    )

    try:
        opportunity = await create_opportunity(
            db, opp_data, organization_id=organization.id, enrich=False
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    if clean_url and not opportunity.official_url:
        opportunity.official_url = clean_url

    try:
        from app.worker import faculty_match_task

        await faculty_match_task(db, [opportunity.id])
    except Exception:
        pass

    audit(db, "quick_capture_opportunity", "opportunity", user, opportunity.id)
    db.commit()
    db.refresh(opportunity)
    return opportunity


@router.get("/opportunities/{opportunity_id}", response_model=OpportunityRead)
def get_opportunity(
    opportunity_id: str,
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> Opportunity:
    return _get_opportunity_for_org(db, opportunity_id, organization)


_CURATOR_FIELDS = {
    "title",
    "entity",
    "country",
    "description",
    "official_url",
    "application_url",
    "open_date",
    "close_date",
    "status",
    "funding_amount_value",
    "funding_amount_currency",
    "funding_amount_raw",
}


@router.patch("/opportunities/{opportunity_id}", response_model=OpportunityRead)
async def update_opportunity(
    opportunity_id: str,
    payload: OpportunityUpdate,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Opportunity:
    from app.services.validation import is_public_http_url

    opportunity = _get_opportunity_for_org(db, opportunity_id, organization)
    changes = payload.model_dump(exclude_unset=True)
    if any(k in _CURATOR_FIELDS for k in changes) and user.role not in {"admin", "manager"}:
        raise HTTPException(
            status_code=403,
            detail="Only admins or managers can edit curated opportunity fields",
        )
    for url_field in ("official_url", "application_url"):
        val = changes.get(url_field)
        if isinstance(val, str) and val.strip() and not is_public_http_url(val.strip()):
            raise HTTPException(
                status_code=400, detail=f"{url_field} must be a valid public HTTP(S) URL"
            )

    for key, value in changes.items():
        setattr(opportunity, key, value)
    await upsert_opportunity_embedding(db, opportunity)
    profile = db.scalar(
        select(OrganizationProfile).where(OrganizationProfile.organization_id == organization.id)
    )
    if profile:
        calculate_score(db, opportunity, profile)
    audit(db, "update_opportunity", "opportunity", user, opportunity.id)
    db.commit()
    db.refresh(opportunity)
    return opportunity


@router.post("/opportunities/{opportunity_id}/favorite", response_model=OpportunityRead)
def favorite_opportunity(
    opportunity_id: str,
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> Opportunity:
    opportunity = _get_opportunity_for_org(db, opportunity_id, organization)
    opportunity.is_favorite = True
    db.commit()
    db.refresh(opportunity)
    return opportunity


@router.delete("/opportunities/{opportunity_id}/favorite", response_model=OpportunityRead)
def unfavorite_opportunity(
    opportunity_id: str,
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> Opportunity:
    opportunity = _get_opportunity_for_org(db, opportunity_id, organization)
    opportunity.is_favorite = False
    db.commit()
    db.refresh(opportunity)
    return opportunity


@router.post("/opportunities/{opportunity_id}/status", response_model=OpportunityRead)
def set_user_status(
    opportunity_id: str,
    status: str,
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> Opportunity:
    opportunity = _get_opportunity_for_org(db, opportunity_id, organization)
    opportunity.user_status = status
    db.commit()
    db.refresh(opportunity)
    return opportunity


@router.get("/opportunities/{opportunity_id}/scores", response_model=list[ScoreRead])
def get_scores(
    opportunity_id: str,
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> list[OpportunityScore]:
    _get_opportunity_for_org(db, opportunity_id, organization)
    return list(
        db.scalars(
            select(OpportunityScore)
            .where(OpportunityScore.opportunity_id == opportunity_id)
            .order_by(OpportunityScore.calculated_at.desc())
        )
    )


@router.post("/opportunities/{opportunity_id}/scores", response_model=ScoreRead)
def score_opportunity(
    opportunity_id: str,
    profile: OrganizationProfile = Depends(get_current_profile),
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> OpportunityScore:
    opportunity = _get_opportunity_for_org(db, opportunity_id, organization)
    score = calculate_score(db, opportunity, profile)
    db.commit()
    db.refresh(score)
    return score


@router.post("/opportunities/{opportunity_id}/reanalyze", response_model=OpportunityRead)
async def reanalyze_single_opportunity(
    opportunity_id: str,
    force: bool = False,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    profile: OrganizationProfile = Depends(get_current_profile),
    db: Session = Depends(get_db),
) -> Opportunity:
    opportunity = _get_opportunity_for_org(db, opportunity_id, organization)
    await reanalyze_opportunity(db, opportunity, force=force)
    calculate_score(db, opportunity, profile)
    audit(db, "reanalyze_opportunity", "opportunity", user, opportunity.id)
    db.commit()
    db.refresh(opportunity)
    return opportunity


@router.post("/opportunities/{opportunity_id}/matches/recompute")
async def recompute_matches(
    opportunity_id: str,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, int]:
    from app.services.matching import match_opportunity

    _get_opportunity_for_org(db, opportunity_id, organization)
    matches = await match_opportunity(db, opportunity_id)
    audit(db, "recompute_matches", "opportunity", user, opportunity_id)
    db.commit()
    return {"updated": len(matches)}


@router.get("/opportunities/{opportunity_id}/calendar.ics")
def download_single_opportunity_ics(
    opportunity_id: str,
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> Response:
    opportunity = _get_opportunity_for_org(db, opportunity_id, organization)
    ics = _build_ics_calendar([opportunity], cal_name=opportunity.title[:60])
    return Response(
        ics,
        media_type="text/calendar; charset=utf-8",
        headers={
            "Content-Disposition": f"attachment; filename=convocatoria-{opportunity.id[:8]}.ics"
        },
    )


@router.get(
    "/opportunities/{opportunity_id}/revisions", response_model=list[OpportunityRevisionRead]
)
def list_opportunity_revisions(
    opportunity_id: str,
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> list[OpportunityRevision]:
    _get_opportunity_for_org(db, opportunity_id, organization)
    return list(
        db.scalars(
            select(OpportunityRevision)
            .where(OpportunityRevision.opportunity_id == opportunity_id)
            .order_by(OpportunityRevision.detected_at.desc())
        )
    )


@router.get("/opportunities/{opportunity_id}/matches", response_model=list[OpportunityMatchRead])
def list_opportunity_matches(
    opportunity_id: str,
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> list[OpportunityMatchRead]:
    _get_opportunity_for_org(db, opportunity_id, organization)
    return _load_matches_for_opp(db, opportunity_id, organization.id)


@router.post(
    "/opportunities/{opportunity_id}/matches/{match_id}/confirm",
    response_model=OpportunityMatchRead,
)
def confirm_faculty_match(
    opportunity_id: str,
    match_id: str,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OpportunityMatchRead:
    """Confirma una sugerencia de facultad: pasa a ``confirmed`` (S4).

    Devuelve el match actualizado (mismo shape que ``GET
    /opportunities/{id}/matches``) con ``status="confirmed"`` y
    ``verified_by`` = id de quien decide, para que el cliente no tenga que
    volver a consultar. Sólo ``confirmed`` cuenta como clasificación para
    alertas, boletines, elegibilidad y brief.

    Idempotente: confirmar un match ya confirmado es un no-op que igual
    responde 200 con el mismo cuerpo, sin reescribir el rastro ni duplicar la
    entrada de auditoría. Un match de otra organización, o de otra
    convocatoria, responde 404 (nunca 403: no se delata que existe).
    """
    return _decide_match(
        db,
        opportunity_id,
        match_id,
        organization,
        user,
        status="confirmed",
        audit_action="confirm_faculty_match",
    )


@router.post(
    "/opportunities/{opportunity_id}/matches/{match_id}/reject",
    response_model=OpportunityMatchRead,
)
def reject_faculty_match(
    opportunity_id: str,
    match_id: str,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OpportunityMatchRead:
    """Rechaza una sugerencia de facultad: pasa a ``rejected`` (S4).

    Devuelve el match actualizado con ``status="rejected"`` y
    ``verified_by`` = id de quien decide. Rechazar un match ya confirmado
    está permitido y lo mueve a ``rejected``: la persona cambió de opinión y
    desde ese momento ningún consumidor lo vuelve a contar como
    clasificación. Rechazar un match ya rechazado es un no-op idempotente
    (200 con el mismo cuerpo, sin duplicar la auditoría). Mismas reglas de
    tenencia que ``confirm``: 404 si el match o la convocatoria no son de la
    organización del llamante.
    """
    return _decide_match(
        db,
        opportunity_id,
        match_id,
        organization,
        user,
        status="rejected",
        audit_action="reject_faculty_match",
    )


@router.post("/opportunities/reanalyze-all")
async def reanalyze_all_opportunities(
    force: bool = False,
    limit: int = Query(default=100, ge=1, le=500),
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    profile: OrganizationProfile = Depends(get_current_profile),
    db: Session = Depends(get_db),
) -> dict[str, int]:
    opportunities = list(
        db.scalars(
            select(Opportunity)
            .where(_opportunity_scope(organization.id))
            .order_by(Opportunity.updated_at.desc())
            .limit(limit)
        )
    )
    processed = 0
    updated = 0
    rescored = 0
    for opportunity in opportunities:
        processed += 1
        before_summary = opportunity.summary
        await reanalyze_opportunity(db, opportunity, force=force)
        calculate_score(db, opportunity, profile)
        if opportunity.summary != before_summary:
            updated += 1
        rescored += 1
    audit(db, "reanalyze_all_opportunities", "opportunity", user, None)
    db.commit()
    return {"processed": processed, "updated": updated, "rescored": rescored}


@router.get(
    "/opportunities/{opportunity_id}/documents", response_model=list[OpportunityDocumentRead]
)
def list_documents(
    opportunity_id: str,
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> list[OpportunityDocument]:
    _get_opportunity_for_org(db, opportunity_id, organization)
    return list(
        db.scalars(
            select(OpportunityDocument)
            .where(OpportunityDocument.opportunity_id == opportunity_id)
            .order_by(OpportunityDocument.created_at.desc())
        )
    )


@router.post("/opportunities/{opportunity_id}/documents", response_model=OpportunityDocumentRead)
async def upload_document(
    opportunity_id: str,
    file: UploadFile = File(...),
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OpportunityDocument:
    _get_opportunity_for_org(db, opportunity_id, organization)
    settings = get_settings()
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="File is empty")
    if len(content) > settings.max_upload_bytes:
        raise HTTPException(status_code=413, detail="File is too large")
    content_type = file.content_type or "application/octet-stream"
    if content_type not in ALLOWED_UPLOAD_TYPES:
        raise HTTPException(status_code=400, detail="File type is not allowed")

    checksum = hashlib.sha256(content).hexdigest()
    safe_name = Path(file.filename or "document").name
    storage_key = f"opportunities/{opportunity_id}/{checksum[:16]}-{safe_name}"
    stored = put_bytes(storage_key, content, content_type)

    document = OpportunityDocument(
        opportunity_id=opportunity_id,
        file_name=safe_name,
        file_type=content_type,
        storage_path=stored.storage_path,
        checksum=checksum,
        text_content=content[:5000].decode("utf-8", errors="ignore")
        if content_type.startswith("text/")
        else "",
    )
    db.add(document)
    db.flush()
    audit(db, "upload_document", "opportunity_document", user, document.id)
    db.commit()
    db.refresh(document)
    return document


@router.get("/opportunity-documents/{document_id}/download")
def download_document(
    document_id: str,
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> Response:
    document = _get_document_for_org(db, document_id, organization)
    if not document.storage_path:
        raise HTTPException(status_code=404, detail="Stored file not found")
    content = read_bytes(document.storage_path)
    return Response(
        content,
        media_type=document.file_type,
        headers={"Content-Disposition": f'attachment; filename="{document.file_name}"'},
    )


@router.get("/opportunities/{opportunity_id}/url-check")
async def check_opportunity_urls(
    opportunity_id: str,
    organization: Organization = Depends(get_current_organization),
    db: Session = Depends(get_db),
) -> dict[str, bool]:
    opportunity = _get_opportunity_for_org(db, opportunity_id, organization)
    import asyncio

    from app.services.validation import async_url_is_reachable

    tasks: dict[str, asyncio.Task[bool]] = {}
    if opportunity.official_url:
        tasks["official_url"] = asyncio.create_task(
            async_url_is_reachable(opportunity.official_url)
        )
    if opportunity.application_url:
        tasks["application_url"] = asyncio.create_task(
            async_url_is_reachable(opportunity.application_url)
        )
    results: dict[str, bool] = {}
    if tasks:
        vals = await asyncio.gather(*tasks.values())
        for k, v in zip(tasks.keys(), vals, strict=False):
            results[k] = bool(v)
    return {
        "official_url": results.get("official_url", False),
        "application_url": results.get("application_url", False),
    }


@router.delete("/opportunity-documents/{document_id}", status_code=204)
def delete_document(
    document_id: str,
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    document = _get_document_for_org(db, document_id, organization)
    if document.storage_path:
        delete_object(document.storage_path)
    audit(db, "delete_document", "opportunity_document", user, document.id)
    db.delete(document)
    db.commit()
