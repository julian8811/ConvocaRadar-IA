"""Multichannel notification dispatch (email, webhook, Microsoft Teams, Slack)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

from app.core.email import send_email
from app.models import Alert
from app.services.validation import is_public_http_url


@dataclass(frozen=True)
class DispatchResult:
    channel: str
    status: str
    detail: str


def _validate_webhook_target(url: str, *, allow_private: bool = False) -> str:
    cleaned = (url or "").strip()
    if not cleaned.startswith(("http://", "https://")):
        raise ValueError("La URL del webhook debe iniciar con http:// o https://")
    if not allow_private and not is_public_http_url(cleaned):
        raise ValueError("La URL del webhook no puede apuntar a direcciones privadas o locales")
    return cleaned


def _build_webhook_payload(alert: Alert) -> dict[str, Any]:
    channel = (alert.channel or "webhook").lower()
    if channel == "teams":
        return {
            "@type": "MessageCard",
            "@context": "http://schema.org/extensions",
            "themeColor": "0e7490",
            "summary": alert.subject,
            "title": alert.subject,
            "text": alert.message,
        }
    if channel == "slack":
        return {
            "text": f"*{alert.subject}*\n{alert.message}",
        }
    return {
        "event": "convocaradar.alert",
        "alert_id": alert.id,
        "alert_type": alert.alert_type,
        "subject": alert.subject,
        "message": alert.message,
        "opportunity_id": alert.opportunity_id,
        "faculty_id": alert.faculty_id,
        "created_at": alert.created_at.isoformat() if alert.created_at else None,
    }


def dispatch_alert(
    alert: Alert,
    *,
    webhook_url: str | None = None,
    allow_private_webhook: bool = False,
) -> DispatchResult:
    """Deliver an ``Alert`` over its configured channel."""
    channel = (alert.channel or "email").lower()
    if channel == "email":
        if not alert.recipient or "@" not in alert.recipient:
            raise ValueError("Alerta de correo sin destinatario válido")
        delivery = send_email(
            recipient=alert.recipient,
            subject=alert.subject,
            message=alert.message,
        )
        return DispatchResult(channel="email", status=delivery.status, detail=delivery.detail)

    if channel in {"webhook", "teams", "slack"}:
        target = _validate_webhook_target(
            webhook_url or alert.recipient,
            allow_private=allow_private_webhook,
        )
        payload = _build_webhook_payload(alert)
        response = httpx.post(target, json=payload, timeout=15)
        if response.is_error:
            raise RuntimeError(
                f"Entrega {channel} rechazó el envío ({response.status_code}): {response.text[:200]}"
            )
        return DispatchResult(
            channel=channel,
            status="sent",
            detail=f"Notificación entregada vía {channel}.",
        )

    raise ValueError(f"Canal de alerta no soportado: {channel}")
