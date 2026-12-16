"""migrate_010

Revision ID: b7d4e2a9c1f3
Revises: 9f3c2b7a1d4e
Create Date: 2026-12-16 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b7d4e2a9c1f3"
down_revision: str | Sequence[str] | None = "9f3c2b7a1d4e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "adjustment_log",
        sa.Column(
            "id",
            sa.UUID(),
            server_default=sa.text("uuid_generate_v7()"),
            nullable=False,
        ),
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("adjustment_id", sa.UUID(), nullable=False),
        sa.Column("employee_id", sa.UUID(), nullable=False),
        sa.Column(
            "previous_values", postgresql.JSONB(astext_type=sa.Text()), nullable=True
        ),
        sa.Column(
            "current_values", postgresql.JSONB(astext_type=sa.Text()), nullable=False
        ),
        sa.Column("created_by", sa.UUID(), nullable=False),
        sa.Column("reason", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="adjustment_log_organization_fk",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["adjustment_id"],
            ["adjustment.id"],
            name="adjustment_log_adjustment_fk",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["employee_id"],
            ["employees.id"],
            name="adjustment_log_employee_fk",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name="adjustment_log_created_by_fk",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="adjustment_log_pk"),
    )
    op.create_index(
        "idx_adjustment_log_org_id",
        "adjustment_log",
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        "idx_adjustment_log_adjustment_id",
        "adjustment_log",
        ["adjustment_id"],
        unique=False,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("idx_adjustment_log_adjustment_id", table_name="adjustment_log")
    op.drop_index("idx_adjustment_log_org_id", table_name="adjustment_log")
    op.drop_table("adjustment_log")
