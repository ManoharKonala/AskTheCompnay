"""Names the person in every query audit log (F-048).

`user_id` only points at built-in accounts, so questions asked by SSO users were stored without a person. Existing rows
get the name of their built-in account; for SSO users it was never stored and stays empty.

Revision ID: 0003_audit_username
Revises: 0002_workspaces_and_admin_events
Create Date: 2026-12-15
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_audit_username"
down_revision: str | None = "0002_workspaces_and_admin_events"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("audit_logs", sa.Column("username", sa.String(), nullable=True))
    op.execute(
        "UPDATE audit_logs SET username = (SELECT users.username FROM users WHERE users.id = audit_logs.user_id)"
    )
    op.create_index("ix_audit_logs_username", "audit_logs", ["username"])


def downgrade() -> None:
    op.drop_index("ix_audit_logs_username", table_name="audit_logs")
    op.drop_column("audit_logs", "username")
