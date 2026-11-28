"""Add collaborative workflow, notes, checklist, saved searches, and endorsement requests.

Revision ID: 0027_platform_complement_suite
Revises: 0026_opportunity_revisions
"""

import sqlalchemy as sa
from alembic import op

revision = "0027_platform_complement_suite"
down_revision = "0026_opportunity_revisions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("opportunities") as batch_op:
        batch_op.add_column(sa.Column("assigned_to_user_id", sa.String(), nullable=True))
        batch_op.add_column(sa.Column("lead_faculty_id", sa.String(), nullable=True))
        batch_op.add_column(sa.Column("awarded_amount", sa.Float(), nullable=True))
        batch_op.create_index("ix_opportunities_assigned_to_user_id", ["assigned_to_user_id"])
        batch_op.create_index("ix_opportunities_lead_faculty_id", ["lead_faculty_id"])

    op.create_table(
        "opportunity_notes",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("organization_id", sa.String(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("opportunity_id", sa.String(), sa.ForeignKey("opportunities.id"), nullable=False),
        sa.Column("author_user_id", sa.String(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("mentions", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_opportunity_notes_organization_id", "opportunity_notes", ["organization_id"])
    op.create_index("ix_opportunity_notes_opportunity_id", "opportunity_notes", ["opportunity_id"])
    op.create_index("ix_opportunity_notes_author_user_id", "opportunity_notes", ["author_user_id"])

    op.create_table(
        "opportunity_checklist_items",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("organization_id", sa.String(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("opportunity_id", sa.String(), sa.ForeignKey("opportunities.id"), nullable=False),
        sa.Column("label", sa.String(), nullable=False),
        sa.Column("category", sa.String(), server_default="document", nullable=False),
        sa.Column("completed", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("document_id", sa.String(), sa.ForeignKey("opportunity_documents.id"), nullable=True),
        sa.Column("completed_by", sa.String(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
    )
    op.create_index(
        "ix_opportunity_checklist_items_organization_id",
        "opportunity_checklist_items",
        ["organization_id"],
    )
    op.create_index(
        "ix_opportunity_checklist_items_opportunity_id",
        "opportunity_checklist_items",
        ["opportunity_id"],
    )

    op.create_table(
        "saved_searches",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("organization_id", sa.String(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("faculty_id", sa.String(), sa.ForeignKey("faculties.id"), nullable=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("filters", sa.JSON(), nullable=False),
        sa.Column("channel", sa.String(), server_default="email", nullable=False),
        sa.Column("webhook_url", sa.String(), nullable=True),
        sa.Column("recipient", sa.String(), nullable=True),
        sa.Column("frequency", sa.String(), server_default="daily", nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("last_notified_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_saved_searches_organization_id", "saved_searches", ["organization_id"])
    op.create_index("ix_saved_searches_user_id", "saved_searches", ["user_id"])

    op.create_table(
        "endorsement_requests",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("organization_id", sa.String(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("opportunity_id", sa.String(), sa.ForeignKey("opportunities.id"), nullable=False),
        sa.Column("requester_user_id", sa.String(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("faculty_id", sa.String(), sa.ForeignKey("faculties.id"), nullable=True),
        sa.Column("research_group", sa.String(), server_default="", nullable=False),
        sa.Column("project_title", sa.String(), nullable=False),
        sa.Column("summary", sa.Text(), server_default="", nullable=False),
        sa.Column("requested_amount", sa.Float(), nullable=True),
        sa.Column("status", sa.String(), server_default="pending", nullable=False),
        sa.Column("reviewer_notes", sa.Text(), nullable=True),
        sa.Column("reviewed_by", sa.String(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_endorsement_requests_organization_id", "endorsement_requests", ["organization_id"])
    op.create_index("ix_endorsement_requests_opportunity_id", "endorsement_requests", ["opportunity_id"])
    op.create_index("ix_endorsement_requests_requester_user_id", "endorsement_requests", ["requester_user_id"])
    op.create_index("ix_endorsement_requests_status", "endorsement_requests", ["status"])


def downgrade() -> None:
    op.drop_index("ix_endorsement_requests_status", table_name="endorsement_requests")
    op.drop_index("ix_endorsement_requests_requester_user_id", table_name="endorsement_requests")
    op.drop_index("ix_endorsement_requests_opportunity_id", table_name="endorsement_requests")
    op.drop_index("ix_endorsement_requests_organization_id", table_name="endorsement_requests")
    op.drop_table("endorsement_requests")

    op.drop_index("ix_saved_searches_user_id", table_name="saved_searches")
    op.drop_index("ix_saved_searches_organization_id", table_name="saved_searches")
    op.drop_table("saved_searches")

    op.drop_index("ix_opportunity_checklist_items_opportunity_id", table_name="opportunity_checklist_items")
    op.drop_index("ix_opportunity_checklist_items_organization_id", table_name="opportunity_checklist_items")
    op.drop_table("opportunity_checklist_items")

    op.drop_index("ix_opportunity_notes_author_user_id", table_name="opportunity_notes")
    op.drop_index("ix_opportunity_notes_opportunity_id", table_name="opportunity_notes")
    op.drop_index("ix_opportunity_notes_organization_id", table_name="opportunity_notes")
    op.drop_table("opportunity_notes")

    with op.batch_alter_table("opportunities") as batch_op:
        batch_op.drop_index("ix_opportunities_lead_faculty_id")
        batch_op.drop_index("ix_opportunities_assigned_to_user_id")
        batch_op.drop_column("awarded_amount")
        batch_op.drop_column("lead_faculty_id")
        batch_op.drop_column("assigned_to_user_id")
