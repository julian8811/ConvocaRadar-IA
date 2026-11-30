"""Audit logging and source health alert functions.

Extracted from ``_legacy.py`` (PR C-2b). Provides audit trail logging,
source health status determination, and source health alert creation.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.core.config import get_settings
from app.models import (
    Alert,
    AuditLog,
    Opportunity,
    OpportunityAxisMatch,
    OpportunityStatus,
    Role,
    SavedSearch,
    Source,
    SourceRun,
    User,
)

# Único estado que cuenta como clasificación (S4). ``suggested`` es la
# propuesta de la máquina y en producción nace del coseno, que es ruido (L5);
# ``rejected`` fue descartado por una persona.
CONFIRMED_MATCH_STATUS = "confirmed"


def confirmed_match_filter() -> ColumnElement[bool]:
    """Predicado SQL: sólo matches confirmados por una persona.

    ``opportunity_axis_matches.status`` separa la propuesta de la máquina
    (``suggested``) de la decisión humana (``confirmed``/``rejected``). Todo
    consumidor que *actúe* sobre un match —manda un mail, arma un boletín,
    alimenta un veredicto de elegibilidad o un brief ejecutivo— debe filtrar
    con este predicado: una sugerencia no tiene a nadie detrás y no puede
    disparar un efecto (S1). Sin el filtro se enviaban asignaciones de
    facultad no verificadas.
    """
    return OpportunityAxisMatch.status == CONFIRMED_MATCH_STATUS


def audit(
    db: Session,
    action: str,
    resource_type: str,
    user: User | None,
    resource_id: str | None = None,
    *,
    metadata: dict[str, object] | None = None,
    ip: str | None = None,
    user_agent: str | None = None,
) -> None:
    db.add(
        AuditLog(
            organization_id=user.organization_id if user else None,
            user_id=user.id if user else None,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            **(dict(metadata_json=metadata) if metadata else {}),
        )
    )


def _source_health_status(recent_runs: list[SourceRun]) -> str:
    failures = sum(1 for run in recent_runs if run.status == "failed")
    if not recent_runs:
        return "idle"
    if recent_runs[0].status == "failed" or failures >= 3:
        return "failing"
    if failures > 0:
        return "degraded"
    return "healthy"


def create_source_health_alert(
    db: Session,
    source: Source,
    *,
    reason: str,
    recipient_email: str | None = None,
) -> Alert | None:
    if not source.organization_id:
        return None
    recipient = recipient_email
    if not recipient:
        recipient = db.scalar(
            select(User.email)
            .where(
                User.organization_id == source.organization_id,
                User.role == Role.admin.value,
            )
            .order_by(User.created_at.asc())
        )
    if not recipient:
        return None
    subject = f"Fuente en observacion: {source.name}"
    existing = db.scalar(
        select(Alert).where(
            Alert.organization_id == source.organization_id,
            Alert.alert_type == "source_health",
            Alert.recipient == recipient,
            Alert.subject == subject,
            Alert.status.in_(["pending", "sent", "paused"]),
        )
    )
    if existing:
        return None
    alert = Alert(
        organization_id=source.organization_id,
        opportunity_id=None,
        alert_type="source_health",
        channel="email",
        recipient=recipient,
        subject=subject,
        message=(
            f"La fuente '{source.name}' ({source.key}) muestra problemas: {reason}. "
            "Revisar selector, credenciales, endpoint o disponibilidad."
        ),
        status="pending",
    )
    db.add(alert)
    return alert


def resolve_alert_recipient(db: Session, organization_id: str) -> str:
    """Resolve best email recipient for org alerts without returning empty string."""
    configured = (get_settings().alert_default_recipient or "").strip()
    if configured:
        return configured
    admin_email = db.scalar(
        select(User.email)
        .where(
            User.organization_id == organization_id,
            User.role == Role.admin.value,
        )
        .order_by(User.created_at.asc())
    )
    if admin_email:
        return admin_email
    any_email = db.scalar(
        select(User.email)
        .where(User.organization_id == organization_id)
        .order_by(User.created_at.asc())
    )
    return any_email or ""


def generate_deadline_alerts(
    db: Session,
    organization_id: str,
    windows: tuple[int, ...] = (15, 7, 3),
) -> list[Alert]:
    """Create deduped Spanish alerts for active opportunities closing within ``windows`` days."""
    recipient = resolve_alert_recipient(db, organization_id)
    if not recipient:
        return []
    now = datetime.now(UTC).replace(tzinfo=None)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    max_window = max(windows) if windows else 15
    horizon = today_start + timedelta(days=max_window + 1)

    opportunities = list(
        db.scalars(
            select(Opportunity).where(
                (Opportunity.organization_id == organization_id)
                | (Opportunity.organization_id.is_(None)),
                Opportunity.status.in_(
                    [OpportunityStatus.open.value, OpportunityStatus.closing_soon.value]
                ),
                Opportunity.close_date.is_not(None),
                Opportunity.close_date >= today_start,
                Opportunity.close_date <= horizon,
            )
        )
    )
    sorted_windows = sorted(windows)
    created: list[Alert] = []
    for opp in opportunities:
        if not opp.close_date:
            continue
        days_left = max((opp.close_date - today_start).days, 0)
        matched_window = next((w for w in sorted_windows if days_left <= w), None)
        if matched_window is None:
            continue
        alert_type = f"deadline_{matched_window}d"
        exists = db.scalar(
            select(Alert).where(
                Alert.organization_id == organization_id,
                Alert.opportunity_id == opp.id,
                Alert.alert_type == alert_type,
            )
        )
        if exists:
            continue
        close_str = opp.close_date.date().isoformat()
        alert = Alert(
            organization_id=organization_id,
            opportunity_id=opp.id,
            faculty_id=opp.lead_faculty_id,
            alert_type=alert_type,
            channel="email",
            recipient=recipient,
            subject=f"Cierre en {days_left} días (ventana T-{matched_window}): {opp.title[:110]}",
            message=(
                f"La convocatoria '{opp.title}' ({opp.entity}) cierra el {close_str} "
                f"(faltan {days_left} días). "
                + (f"Enlace: {opp.official_url}" if opp.official_url else "")
            ).strip(),
            status="pending",
        )
        db.add(alert)
        created.append(alert)
    if created:
        db.flush()
    return created


def run_saved_searches(
    db: Session,
    organization_id: str,
    *,
    search_id: str | None = None,
) -> list[Alert]:
    """Evaluate enabled SavedSearch subscriptions and emit multichannel alerts for matches."""
    from app.services.search import build_opportunity_query

    stmt = select(SavedSearch).where(
        SavedSearch.organization_id == organization_id,
        SavedSearch.enabled.is_(True),
    )
    if search_id:
        stmt = stmt.where(SavedSearch.id == search_id)
    searches = list(db.scalars(stmt))
    if not searches:
        return []

    created: list[Alert] = []
    now = datetime.now(UTC).replace(tzinfo=None)
    for sub in searches:
        filters = sub.filters or {}
        opp_stmt = build_opportunity_query(
            organization_id,
            country=filters.get("country") or None,
            category=filters.get("category") or None,
            status=filters.get("status") or None,
            search=filters.get("search") or None,
            min_amount=filters.get("min_amount"),
            faculty=filters.get("faculty") or None,
        )
        if sub.last_notified_at is not None:
            opp_stmt = opp_stmt.where(Opportunity.created_at >= sub.last_notified_at)
        matches = list(db.scalars(opp_stmt.limit(10)))
        if not matches:
            sub.last_notified_at = now
            continue

        channel = sub.channel or "email"
        if channel in {"webhook", "teams", "slack"}:
            target = (sub.webhook_url or sub.recipient or "").strip()
        else:
            target = (sub.recipient or resolve_alert_recipient(db, organization_id)).strip()
        if not target:
            continue

        for opp in matches[:5]:
            dedup = db.scalar(
                select(Alert).where(
                    Alert.organization_id == organization_id,
                    Alert.opportunity_id == opp.id,
                    Alert.alert_type == f"saved_search:{sub.id}",
                )
            )
            if dedup:
                continue
            close_str = opp.close_date.date().isoformat() if opp.close_date else "Por definir"
            alert = Alert(
                organization_id=organization_id,
                opportunity_id=opp.id,
                faculty_id=sub.faculty_id,
                alert_type=f"saved_search:{sub.id}",
                channel=channel,
                recipient=target,
                subject=f"[{sub.name}] {opp.title[:100]}",
                message=(
                    f"Nueva coincidencia para tu búsqueda '{sub.name}': {opp.title} "
                    f"({opp.entity}, cierre: {close_str}). "
                    + (f"{opp.official_url}" if opp.official_url else "")
                ).strip(),
                status="pending",
            )
            db.add(alert)
            created.append(alert)
        sub.last_notified_at = now
    if created:
        db.flush()
    return created


def dispatch_pending_alerts(
    db: Session,
    organization_id: str,
    *,
    limit: int = 25,
) -> dict[str, int]:
    """Automatically dispatch pending alerts over email/Teams/Slack/webhook."""
    from app.services.notifications import dispatch_alert

    settings = get_settings()
    email_ready = bool(
        (settings.resend_api_key or "").strip() or (settings.smtp_host or "").strip()
    )

    pending = list(
        db.scalars(
            select(Alert)
            .where(
                Alert.organization_id == organization_id,
                Alert.status == "pending",
            )
            .order_by(Alert.created_at.asc())
            .limit(limit)
        )
    )
    sent = 0
    skipped = 0
    failed = 0
    now = datetime.now(UTC).replace(tzinfo=None)

    for alert in pending:
        channel = (alert.channel or "email").lower()
        if channel == "email" and not email_ready:
            skipped += 1
            continue
        try:
            res = dispatch_alert(alert)
            if res.status == "sent":
                alert.status = "sent"
                alert.sent_at = now
                sent += 1
            else:
                skipped += 1
        except Exception:
            alert.status = "failed"
            failed += 1

    if pending:
        db.flush()
    return {"inspected": len(pending), "sent": sent, "skipped": skipped, "failed": failed}


def run_weekly_faculty_bulletins(
    db: Session,
    organization_id: str,
    *,
    limit: int = 20,
) -> list[dict[str, object]]:
    """Generate weekly HTML faculty bulletins + 14-day public share links if none recent."""
    import secrets

    from app.models import Faculty, Organization, Report, ReportShareLink
    from app.services.export import generate_report_html

    org = db.get(Organization, organization_id)
    if not org:
        return []

    cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=6)
    recent_reports = list(
        db.scalars(
            select(Report).where(
                Report.organization_id == organization_id,
                Report.created_at >= cutoff,
            )
        )
    )
    recent_faculty_ids = {
        str((r.filters or {}).get("faculty_id") or "")
        for r in recent_reports
        if (r.filters or {}).get("faculty_id")
    }

    recipient = resolve_alert_recipient(db, organization_id)
    faculties = list(db.scalars(select(Faculty).order_by(Faculty.key.asc())))
    generated: list[dict[str, object]] = []
    now = datetime.now(UTC).replace(tzinfo=None)

    for fac in faculties:
        if fac.id in recent_faculty_ids:
            continue
        # S1/S4: el boletín semanal es un mail que sale de la institución, así
        # que sólo puede alimentarse de matches confirmados.
        matched_ids = list(
            db.scalars(
                select(OpportunityAxisMatch.opportunity_id)
                .where(
                    OpportunityAxisMatch.organization_id == organization_id,
                    OpportunityAxisMatch.faculty_id == fac.id,
                    confirmed_match_filter(),
                )
                .order_by(OpportunityAxisMatch.final_score.desc())
                .limit(limit * 2)
            )
        )
        unique_ids = list(dict.fromkeys(matched_ids))
        if not unique_ids:
            # Sin clasificación confirmada esta facultad no recibe boletín. El
            # antiguo fallback al catálogo abierto mandaba un boletín que no
            # respaldaba ningún match confirmado, justo lo que S1 prohíbe.
            continue
        opps = list(
            db.scalars(
                select(Opportunity)
                .where(
                    Opportunity.id.in_(unique_ids),
                    Opportunity.status != OpportunityStatus.closed.value,
                    Opportunity.status != OpportunityStatus.archived.value,
                )
                .limit(limit)
            )
        )
        if not opps:
            continue

        title = f"Boletín semanal — {fac.name} ({now.date().isoformat()})"
        html_content = generate_report_html(title, org, opps)
        report = Report(
            organization_id=organization_id,
            title=title,
            filters={"faculty_id": fac.id, "faculty_name": fac.name, "weekly_auto": True},
            format="html",
            html_content=html_content,
        )
        db.add(report)
        db.flush()

        token = secrets.token_urlsafe(24)
        link = ReportShareLink(
            organization_id=organization_id,
            report_id=report.id,
            token=token,
            label=f"Boletín semanal {fac.name}",
            expires_at=now + timedelta(days=14),
        )
        db.add(link)
        if recipient:
            db.add(
                Alert(
                    organization_id=organization_id,
                    faculty_id=fac.id,
                    alert_type="weekly_faculty_bulletin",
                    channel="email",
                    recipient=recipient,
                    subject=title,
                    message=f"Se generó el boletín semanal para {fac.name} con {len(opps)} convocatorias. Enlace público: /api/v1/public/reports/{token}",
                    status="pending",
                )
            )
        generated.append(
            {"faculty_id": fac.id, "report_id": report.id, "token": token, "count": len(opps)}
        )

    if generated:
        db.flush()
    return generated
