"""Scope faculty catalog rows to an organization.

Revision ID: 0029_faculty_organization_scope
Revises: 0028_institutional_intelligence_suite

Existing deployments are single-campus, so current faculty, axis, and
profile rows are backfilled to the oldest organization.
"""

import sqlalchemy as sa
from alembic import op

revision = "0029_faculty_organization_scope"
down_revision = "0028_institutional_intelligence_suite"
branch_labels = None
depends_on = None


def _columns(inspector: sa.Inspector, table: str) -> set[str]:
    if table not in inspector.get_table_names():
        return set()
    return {column["name"] for column in inspector.get_columns(table)}


def _index_names(inspector: sa.Inspector, table: str) -> set[str]:
    if table not in inspector.get_table_names():
        return set()
    return {index["name"] for index in inspector.get_indexes(table) if index.get("name")}


def _unique_names(inspector: sa.Inspector, table: str) -> set[str]:
    if table not in inspector.get_table_names():
        return set()
    names = {constraint["name"] for constraint in inspector.get_unique_constraints(table) if constraint.get("name")}
    names.update(_index_names(inspector, table))
    return names


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    for table in ("faculties", "institutional_axes", "faculty_profiles"):
        if "organization_id" not in _columns(inspector, table):
            op.add_column(table, sa.Column("organization_id", sa.String(), nullable=True))
            op.create_index(f"ix_{table}_organization_id", table, ["organization_id"])

    oldest = bind.execute(
        sa.text("SELECT id FROM organizations ORDER BY created_at ASC LIMIT 1")
    ).scalar()
    if oldest:
        for table in ("faculties", "institutional_axes", "faculty_profiles"):
            bind.execute(
                sa.text(
                    f"UPDATE {table} SET organization_id = :org_id WHERE organization_id IS NULL"
                ),
                {"org_id": oldest},
            )

    inspector = sa.inspect(bind)
    faculty_indexes = _index_names(inspector, "faculties")
    if "ix_faculties_key" in faculty_indexes:
        op.drop_index("ix_faculties_key", table_name="faculties")
        op.create_index("ix_faculties_key", "faculties", ["key"], unique=False)
    if "ix_faculties_slug" in faculty_indexes:
        op.drop_index("ix_faculties_slug", table_name="faculties")
        op.create_index("ix_faculties_slug", "faculties", ["slug"], unique=False)
    axis_indexes = _index_names(inspector, "institutional_axes")
    if "ix_institutional_axes_key" in axis_indexes:
        op.drop_index("ix_institutional_axes_key", table_name="institutional_axes")
        op.create_index("ix_institutional_axes_key", "institutional_axes", ["key"], unique=False)

    uniques = _unique_names(inspector, "faculties")
    if "uq_faculties_org_key" not in uniques:
        op.create_unique_constraint("uq_faculties_org_key", "faculties", ["organization_id", "key"])
    if "uq_faculties_org_slug" not in uniques:
        op.create_unique_constraint("uq_faculties_org_slug", "faculties", ["organization_id", "slug"])
    axis_uniques = _unique_names(inspector, "institutional_axes")
    if "uq_institutional_axes_org_key" not in axis_uniques:
        op.create_unique_constraint(
            "uq_institutional_axes_org_key",
            "institutional_axes",
            ["organization_id", "key"],
        )

    remaining_null = False
    for table in ("faculties", "institutional_axes", "faculty_profiles"):
        nulls = bind.execute(
            sa.text(f"SELECT COUNT(*) FROM {table} WHERE organization_id IS NULL")
        ).scalar()
        if nulls:
            remaining_null = True
    if not remaining_null:
        for table in ("faculties", "institutional_axes", "faculty_profiles"):
            with op.batch_alter_table(table) as batch:
                batch.alter_column("organization_id", existing_type=sa.String(), nullable=False)
                batch.create_foreign_key(
                    f"fk_{table}_organization_id",
                    "organizations",
                    ["organization_id"],
                    ["id"],
                )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    for table in ("faculty_profiles", "institutional_axes", "faculties"):
        fks = {fk["name"] for fk in inspector.get_foreign_keys(table) if fk.get("name")}
        if f"fk_{table}_organization_id" in fks:
            op.drop_constraint(f"fk_{table}_organization_id", table, type_="foreignkey")
        uniques = _unique_names(inspector, table)
        if table == "faculties":
            if "uq_faculties_org_slug" in uniques:
                op.drop_constraint("uq_faculties_org_slug", table, type_="unique")
            if "uq_faculties_org_key" in uniques:
                op.drop_constraint("uq_faculties_org_key", table, type_="unique")
        if table == "institutional_axes" and "uq_institutional_axes_org_key" in uniques:
            op.drop_constraint("uq_institutional_axes_org_key", table, type_="unique")
        indexes = _index_names(inspector, table)
        if f"ix_{table}_organization_id" in indexes:
            op.drop_index(f"ix_{table}_organization_id", table_name=table)
        if "organization_id" in _columns(inspector, table):
            op.drop_column(table, "organization_id")

    op.drop_index("ix_faculties_key", table_name="faculties")
    op.create_index("ix_faculties_key", "faculties", ["key"], unique=True)
    op.drop_index("ix_faculties_slug", table_name="faculties")
    op.create_index("ix_faculties_slug", "faculties", ["slug"], unique=True)
    op.drop_index("ix_institutional_axes_key", table_name="institutional_axes")
    op.create_index("ix_institutional_axes_key", "institutional_axes", ["key"], unique=True)
