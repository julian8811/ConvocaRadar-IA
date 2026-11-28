"""Organization and profile Pydantic schemas."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class OrganizationRead(BaseModel):
    id: str
    name: str
    slug: str
    type: str
    country: str
    website: str | None = None

    model_config = {"from_attributes": True}


class OrganizationUpdate(BaseModel):
    name: str | None = None
    type: str | None = None
    country: str | None = None
    website: str | None = None


class OrganizationProfileUpsert(BaseModel):
    description: str = ""
    country: str = "Colombia"
    regions_of_interest: list[str] = Field(default_factory=list)
    organization_type: str = "other"
    areas_of_interest: list[str] = Field(default_factory=list)
    funding_types: list[str] = Field(default_factory=list)
    min_funding_amount: float | None = None
    max_funding_amount: float | None = None
    preferred_currencies: list[str] = Field(default_factory=list)
    eligible_international: bool = True
    languages: list[str] = Field(default_factory=lambda: ["es"])
    has_research_groups: bool = False
    has_company_partners: bool = False
    has_university_partners: bool = False
    application_capacity: Literal["low", "medium", "high"] = "medium"


class OrganizationProfileRead(OrganizationProfileUpsert):
    id: str
    organization_id: str

    model_config = {"from_attributes": True}


class OrgMemberRead(BaseModel):
    id: str
    email: str
    name: str
    role: str
    created_at: datetime

    model_config = {"from_attributes": True}


class RoleUpdateRequest(BaseModel):
    role: Literal["admin", "manager", "member", "researcher", "viewer"]


class OrgMemberCreate(BaseModel):
    email: str = Field(min_length=5, max_length=200)
    name: str = Field(min_length=2, max_length=160)
    role: Literal["admin", "manager", "member", "researcher", "viewer"] = "researcher"
    password: str | None = Field(default=None, min_length=10, max_length=128)


class OrgMemberInviteRead(BaseModel):
    member: OrgMemberRead
    temp_password: str | None = None
    reset_url: str


class MemberResetLinkRead(BaseModel):
    member_id: str
    reset_url: str


class EndorsementRequestCreate(BaseModel):
    faculty_id: str | None = None
    research_group: str = ""
    project_title: str = Field(min_length=3, max_length=300)
    summary: str = ""
    requested_amount: float | None = None


class EndorsementRequestUpdate(BaseModel):
    status: Literal["pending", "in_review", "faculty_approved", "approved", "rejected"]
    reviewer_notes: str | None = None


class EndorsementRequestRead(BaseModel):
    id: str
    organization_id: str
    opportunity_id: str
    opportunity_title: str = ""
    requester_user_id: str
    requester_name: str = ""
    faculty_id: str | None = None
    faculty_name: str | None = None
    research_group: str
    project_title: str
    summary: str
    requested_amount: float | None = None
    status: str
    reviewer_notes: str | None = None
    reviewed_by: str | None = None
    created_at: datetime
    updated_at: datetime
