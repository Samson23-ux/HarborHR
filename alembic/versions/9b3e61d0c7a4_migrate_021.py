"""migrate_021

Revision ID: 9b3e61d0c7a4
Revises: f4aca3185d7f
Create Date: 2026-12-31 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "9b3e61d0c7a4"
down_revision: str | Sequence[str] | None = "f4aca3185d7f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    # the run's prorated pay per component (the sum of its segments'), so the
    # dashboard's cost breakdown reads one row instead of every segment; null for
    # runs calculated before this column existed
    op.add_column(
        "payroll_run",
        sa.Column("prorated_pay", postgresql.JSONB(), nullable=True),
    )
    op.drop_index("idx_payroll_run_status_org_id", table_name="payroll_run")
    op.create_index(
        "idx_payroll_run_status_org_id",
        "payroll_run",
        ["run_status", "organization_id", "period"],
        unique=False,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("idx_payroll_run_status_org_id", table_name="payroll_run")
    op.create_index(
        "idx_payroll_run_status_org_id",
        "payroll_run",
        ["run_status", "organization_id"],
        unique=False,
    )
    op.drop_column("payroll_run", "prorated_pay")
