"""Alert, saved search, and audit-log Pydantic schemas."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, EmailStr, Field, TypeAdapter, model_validator

_EMAIL_ADAPTER = TypeAdapter(EmailStr)


class AlertCreate(BaseModel):
    opportunity_id: str | None = None
    alert_type: str
    channel: Literal["email", "webhook", "teams", "slack"] = "email"
    recipient: str
    subject: str
    message: str
    scheduled_at: datetime | None = None

    @model_validator(mode="after")
    def validate_recipient_for_channel(self):
        if self.channel == "email":
            _EMAIL_ADAPTER.validate_python(self.recipient)
        elif not self.recipient.startswith(("http://", "https://")):
            raise ValueError("Webhook/Teams/Slack alerts require an http(s) recipient URL")
        return self


class AlertUpdate(BaseModel):
    status: Literal["pending", "paused", "sent", "failed"] | None = None
    recipient: str | None = None
    subject: str | None = None
    message: str | None = None
    scheduled_at: datetime | None = None


class AlertTestRequest(BaseModel):
    recipient: EmailStr


class AlertRead(BaseModel):
    id: str
    organization_id: str
    opportunity_id: str | None = None
    faculty_id: str | None = None
    alert_type: str
    channel: str
    recipient: str
    subject: str
    message: str
    status: str
    scheduled_at: datetime | None = None
    sent_at: datetime | None = None
    created_at: datetime

    model_config = {"from_attributes": True}


class SavedSearchCreate(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    faculty_id: str | None = None
    filters: dict[str, Any] = Field(default_factory=dict)
    channel: Literal["email", "webhook", "teams", "slack"] = "email"
    webhook_url: str | None = None
    recipient: str | None = None
    frequency: Literal["realtime", "daily", "weekly"] = "daily"
    enabled: bool = True


class SavedSearchUpdate(BaseModel):
    name: str | None = None
    faculty_id: str | None = None
    filters: dict[str, Any] | None = None
    channel: Literal["email", "webhook", "teams", "slack"] | None = None
    webhook_url: str | None = None
    recipient: str | None = None
    frequency: Literal["realtime", "daily", "weekly"] | None = None
    enabled: bool | None = None


class SavedSearchRead(BaseModel):
    id: str
    organization_id: str
    user_id: str
    faculty_id: str | None = None
    name: str
    filters: dict[str, Any] = Field(default_factory=dict)
    channel: str
    webhook_url: str | None = None
    recipient: str | None = None
    frequency: str
    enabled: bool
    last_notified_at: datetime | None = None
    created_at: datetime

    model_config = {"from_attributes": True}


class RetryFailedAlertsResult(BaseModel):
    retried: int
    sent: int
    failed: int


class AuditLogRead(BaseModel):
    id: str
    organization_id: str | None
    user_id: str | None
    action: str
    resource_type: str
    resource_id: str | None
    metadata_json: dict[str, Any]
    created_at: datetime

    model_config = {"from_attributes": True}
