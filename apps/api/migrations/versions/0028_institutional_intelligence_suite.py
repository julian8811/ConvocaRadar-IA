"""Add institutional intelligence suite tables (groups, partners, assets, budgets, share links, post-award).

Revision ID: 0028_institutional_intelligence_suite
Revises: 0027_platform_complement_suite
"""

import sqlalchemy as sa
from alembic import op

revision = "0028_institutional_intelligence_suite"
down_revision = "0027_platform_complement_suite"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "research_groups",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("organization_id", sa.String(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("faculty_id", sa.String(), sa.ForeignKey("faculties.id"), nullable=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("colciencias_code", sa.String(), nullable=True),
        sa.Column("category", sa.String(), server_default="", nullable=False),
        sa.Column("leader_name", sa.String(), server_default="", nullable=False),
        sa.Column("leader_email", sa.String(), server_default="", nullable=False),
        sa.Column("research_lines", sa.JSON(), nullable=False),
        sa.Column("keywords", sa.JSON(), nullable=False),
        sa.Column("gruplac_url", sa.String(), nullable=True),
        sa.Column("active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_research_groups_organization_id", "research_groups", ["organization_id"])

    op.create_table(
        "external_partners",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("organization_id", sa.String(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("partner_type", sa.String(), server_default="company", nullable=False),
        sa.Column("country", sa.String(), server_default="Colombia", nullable=False),
        sa.Column("sector", sa.String(), server_default="", nullable=False),
        sa.Column("website", sa.String(), nullable=True),
        sa.Column("contact_name", sa.String(), server_default="", nullable=False),
        sa.Column("contact_email", sa.String(), server_default="", nullable=False),
        sa.Column("capabilities", sa.JSON(), nullable=False),
        sa.Column("agreement_status", sa.String(), server_default="active", nullable=False),
        sa.Column("notes", sa.Text(), server_default="", nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_external_partners_organization_id", "external_partners", ["organization_id"])

    op.create_table(
        "institutional_assets",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("organization_id", sa.String(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("faculty_id", sa.String(), sa.ForeignKey("faculties.id"), nullable=True),
        sa.Column("asset_type", sa.String(), server_default="capacity", nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("description", sa.Text(), server_default="", nullable=False),
        sa.Column("tags", sa.JSON(), nullable=False),
        sa.Column("evidence_url", sa.String(), nullable=True),
        sa.Column("metrics", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_institutional_assets_organization_id", "institutional_assets", ["organization_id"])
    op.create_index("ix_institutional_assets_asset_type", "institutional_assets", ["asset_type"])

    op.create_table(
        "proposal_budgets",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("organization_id", sa.String(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("opportunity_id", sa.String(), sa.ForeignKey("opportunities.id"), nullable=False),
        sa.Column("created_by", sa.String(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("currency", sa.String(), server_default="COP", nullable=False),
        sa.Column("total_requested", sa.Float(), server_default="0", nullable=False),
        sa.Column("total_cofinancing_cash", sa.Float(), server_default="0", nullable=False),
        sa.Column("total_cofinancing_inkind", sa.Float(), server_default="0", nullable=False),
        sa.Column("items", sa.JSON(), nullable=False),
        sa.Column("notes", sa.Text(), server_default="", nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("organization_id", "opportunity_id", name="uq_proposal_budgets_org_opp"),
    )
    op.create_index("ix_proposal_budgets_organization_id", "proposal_budgets", ["organization_id"])
    op.create_index("ix_proposal_budgets_opportunity_id", "proposal_budgets", ["opportunity_id"])

    op.create_table(
        "report_share_links",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("organization_id", sa.String(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("report_id", sa.String(), sa.ForeignKey("reports.id"), nullable=False),
        sa.Column("created_by", sa.String(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("token", sa.String(), nullable=False),
        sa.Column("label", sa.String(), server_default="", nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("revoked", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("view_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_viewed_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("token", name="uq_report_share_links_token"),
    )
    op.create_index("ix_report_share_links_organization_id", "report_share_links", ["organization_id"])
    op.create_index("ix_report_share_links_report_id", "report_share_links", ["report_id"])
    op.create_index("ix_report_share_links_token", "report_share_links", ["token"])

    op.create_table(
        "post_award_records",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("organization_id", sa.String(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("opportunity_id", sa.String(), sa.ForeignKey("opportunities.id"), nullable=True),
        sa.Column("endorsement_request_id", sa.String(), sa.ForeignKey("endorsement_requests.id"), nullable=True),
        sa.Column("project_title", sa.String(), nullable=False),
        sa.Column("outcome", sa.String(), server_default="submitted", nullable=False),
        sa.Column("awarded_amount", sa.Float(), nullable=True),
        sa.Column("currency", sa.String(), server_default="COP", nullable=False),
        sa.Column("submitted_at", sa.DateTime(), nullable=True),
        sa.Column("decision_at", sa.DateTime(), nullable=True),
        sa.Column("evaluator_feedback", sa.Text(), server_default="", nullable=False),
        sa.Column("lessons_learned", sa.Text(), server_default="", nullable=False),
        sa.Column("deliverables", sa.JSON(), nullable=False),
        sa.Column("created_by", sa.String(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_post_award_records_organization_id", "post_award_records", ["organization_id"])
    op.create_index("ix_post_award_records_opportunity_id", "post_award_records", ["opportunity_id"])
    op.create_index("ix_post_award_records_outcome", "post_award_records", ["outcome"])


def downgrade() -> None:
    op.drop_index("ix_post_award_records_outcome", table_name="post_award_records")
    op.drop_index("ix_post_award_records_opportunity_id", table_name="post_award_records")
    op.drop_index("ix_post_award_records_organization_id", table_name="post_award_records")
    op.drop_table("post_award_records")

    op.drop_index("ix_report_share_links_token", table_name="report_share_links")
    op.drop_index("ix_report_share_links_report_id", table_name="report_share_links")
    op.drop_index("ix_report_share_links_organization_id", table_name="report_share_links")
    op.drop_table("report_share_links")

    op.drop_index("ix_proposal_budgets_opportunity_id", table_name="proposal_budgets")
    op.drop_index("ix_proposal_budgets_organization_id", table_name="proposal_budgets")
    op.drop_table("proposal_budgets")

    op.drop_index("ix_institutional_assets_asset_type", table_name="institutional_assets")
    op.drop_index("ix_institutional_assets_organization_id", table_name="institutional_assets")
    op.drop_table("institutional_assets")

    op.drop_index("ix_external_partners_organization_id", table_name="external_partners")
    op.drop_table("external_partners")

    op.drop_index("ix_research_groups_organization_id", table_name="research_groups")
    op.drop_table("research_groups")
