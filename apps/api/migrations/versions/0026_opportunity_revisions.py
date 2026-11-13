"""opportunity_revisions: enmiendas detectadas (B3).

Revision ID: 0026_opportunity_revisions
Revises: 0025_opportunity_archived_at

Antes ``_update_opportunity`` era backfill-only: solo rellenaba campos
vacíos, así que una prórroga de plazo en la fuente era invisible por diseño.
Ahora ``close_date`` y ``open_date`` se aplican si cambian y el antes/después
queda registrado acá para poder avisar y auditar.

No migra datos: la tabla empieza vacía. El histórico de enmiendas se empieza
a construir desde el deploy.
"""
import sqlalchemy as sa
from alembic import op

revision = "0026_opportunity_revisions"
down_revision = "0025_opportunity_archived_at"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "opportunity_revisions",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "opportunity_id", sa.String(), sa.ForeignKey("opportunities.id"), nullable=False
        ),
        sa.Column("field", sa.String(), nullable=False),
        sa.Column("old_value", sa.String(), nullable=True),
        sa.Column("new_value", sa.String(), nullable=True),
        sa.Column("detected_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
    )
    op.create_index(
        "ix_opportunity_revisions_opportunity_id",
        "opportunity_revisions",
        ["opportunity_id"],
    )
    op.create_index("ix_opportunity_revisions_field", "opportunity_revisions", ["field"])
    op.create_index(
        "ix_opportunity_revisions_detected_at",
        "opportunity_revisions",
        ["detected_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_opportunity_revisions_detected_at", table_name="opportunity_revisions")
    op.drop_index("ix_opportunity_revisions_field", table_name="opportunity_revisions")
    op.drop_index(
        "ix_opportunity_revisions_opportunity_id", table_name="opportunity_revisions"
    )
    op.drop_table("opportunity_revisions")
