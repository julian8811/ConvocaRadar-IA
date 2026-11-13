"""Durable pending-opportunity queue (T5).

Revision ID: 0024_pending_opportunities
Revises: 0023_disable_zero_yield_sources

Motivation (measured 2026-11, 30 days of production): 10.143 candidates were
discarded by ``PERSIST_MAX_ITEMS_PER_RUN`` across 56 sources. The cap is
applied *before* dedup, so those items were lost without any way to know
whether they were new. This table keeps them.

Behaviour with this migration applied:
- ``_persist_opportunities`` enqueues the overflow instead of dropping it.
- ``run_source_inline`` drains up to 50 rows per run for the same source,
  before fetching, FIFO by ``created_at``.
- Rows park as ``failed`` after 3 attempts; ``done`` rows are kept for audit.

No data is migrated or deleted; the table starts empty.
"""
import sqlalchemy as sa
from alembic import op

revision = "0024_pending_opportunities"
down_revision = "0023_disable_zero_yield_sources"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pending_opportunities",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("source_id", sa.String(), sa.ForeignKey("sources.id"), nullable=False),
        sa.Column(
            "organization_id", sa.String(), sa.ForeignKey("organizations.id"), nullable=True
        ),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("reason", sa.String(), nullable=False, server_default="count_cap"),
        sa.Column("status", sa.String(), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
    )
    op.create_index(
        "ix_pending_opportunities_source_status",
        "pending_opportunities",
        ["source_id", "status"],
    )
    op.create_index(
        "ix_pending_opportunities_created_at",
        "pending_opportunities",
        ["created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_pending_opportunities_created_at", table_name="pending_opportunities")
    op.drop_index("ix_pending_opportunities_source_status", table_name="pending_opportunities")
    op.drop_table("pending_opportunities")
