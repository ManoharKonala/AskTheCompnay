"""Workspaces (multi-tenancy) and the admin event trail (F-028).

Creates the `workspaces` table with a 'default' workspace (id 1), adds a non-null
`workspace_id` to users, documents, audit_logs and failed_ingestions, and moves every
existing row into the default workspace. Also creates `admin_events`.

Revision ID: 0002_workspaces_and_admin_events
Revises: 0001_initial_schema
Create Date: 2026-12-09
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_workspaces_and_admin_events"
down_revision: str | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DEFAULT_WORKSPACE_ID = 1
SCOPED_TABLES = ("users", "documents", "audit_logs", "failed_ingestions")


def upgrade() -> None:
    workspaces = op.create_table(
        "workspaces",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("slug", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_workspaces_slug", "workspaces", ["slug"], unique=True)
    op.bulk_insert(workspaces, [{"id": DEFAULT_WORKSPACE_ID, "slug": "default", "name": "Default workspace"}])

    for table in SCOPED_TABLES:
        # The temporary server default backfills existing rows; it is dropped again so that
        # new rows must always name their workspace explicitly.
        with op.batch_alter_table(table) as batch:
            batch.add_column(
                sa.Column(
                    "workspace_id",
                    sa.Integer(),
                    nullable=False,
                    server_default=sa.text(str(DEFAULT_WORKSPACE_ID)),
                )
            )
            batch.create_foreign_key(f"fk_{table}_workspace_id", "workspaces", ["workspace_id"], ["id"])
            batch.create_index(f"ix_{table}_workspace_id", ["workspace_id"])
        with op.batch_alter_table(table) as batch:
            batch.alter_column("workspace_id", server_default=None)

    op.create_table(
        "admin_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("workspace_id", sa.Integer(), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("actor", sa.String(), nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("target", sa.String(), nullable=True),
        sa.Column("details", sa.JSON(), nullable=True),
        sa.Column("timestamp", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_admin_events_workspace_id", "admin_events", ["workspace_id"])
    op.create_index("ix_admin_events_action", "admin_events", ["action"])
    op.create_index("ix_admin_events_timestamp", "admin_events", ["timestamp"])


def downgrade() -> None:
    op.drop_index("ix_admin_events_timestamp", table_name="admin_events")
    op.drop_index("ix_admin_events_action", table_name="admin_events")
    op.drop_index("ix_admin_events_workspace_id", table_name="admin_events")
    op.drop_table("admin_events")
    for table in reversed(SCOPED_TABLES):
        with op.batch_alter_table(table) as batch:
            batch.drop_index(f"ix_{table}_workspace_id")
            batch.drop_constraint(f"fk_{table}_workspace_id", type_="foreignkey")
            batch.drop_column("workspace_id")
    op.drop_index("ix_workspaces_slug", table_name="workspaces")
    op.drop_table("workspaces")
