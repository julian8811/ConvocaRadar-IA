"""archived_at en opportunities (B1).

Revision ID: 0025_opportunity_archived_at
Revises: 0024_pending_opportunities

Retención: el sweeper diario de vencidas deja de borrar filas. Marca
``status='archived'`` + ``archived_at`` para que el historial sobreviva
(análisis de cobertura, estacionalidad y evidencia de extracción).

No migra datos: las filas existentes quedan con ``archived_at`` NULL.
"""
import sqlalchemy as sa
from alembic import op

revision = "0025_opportunity_archived_at"
down_revision = "0024_pending_opportunities"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("opportunities", sa.Column("archived_at", sa.DateTime(), nullable=True))
    op.create_index("ix_opportunities_archived_at", "opportunities", ["archived_at"])


def downgrade() -> None:
    op.drop_index("ix_opportunities_archived_at", table_name="opportunities")
    op.drop_column("opportunities", "archived_at")
