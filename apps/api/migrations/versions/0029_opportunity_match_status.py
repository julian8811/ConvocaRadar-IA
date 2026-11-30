"""status en opportunity_axis_matches (T1, S2/S4).

Revision ID: 0029_opportunity_match_status
Revises: 0028_institutional_intelligence_suite

Un match puede ser una sugerencia de la máquina (``suggested``) o una
clasificación decidida por una persona (``confirmed``/``rejected``). Sólo
``confirmed`` cuenta como clasificación para los consumidores (alertas,
boletines, elegibilidad, brief).

Backfill (decisión L3): las filas existentes son sugerencias no
verificadas. La columna se agrega NOT NULL con server default
``suggested``, así que SQLite rellena las filas previas con ese valor y
PostgreSQL (11+) aplica el mismo default al leerlas. ``verified_by`` no se
toca: sigue siendo el rastro de auditoría de quién confirmó.

Sin CHECK constraint ni índice: los tres valores válidos los garantiza la
capa de aplicación y un CHECK impediría añadir estados futuros sin otra
migración; el filtro por ``status`` corre sobre una tabla pequeña (~2.331
filas), así que el índice puede añadirse cuando T3 tenga consultas reales.
"""

import sqlalchemy as sa
from alembic import op

revision = "0029_opportunity_match_status"
down_revision = "0028_institutional_intelligence_suite"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "opportunity_axis_matches",
        sa.Column("status", sa.String(), nullable=False, server_default="suggested"),
    )


def downgrade() -> None:
    op.drop_column("opportunity_axis_matches", "status")
