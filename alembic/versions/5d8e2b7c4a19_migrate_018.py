"""migrate_018

Revision ID: 5d8e2b7c4a19
Revises: 11c2f92400e8
Create Date: 2026-12-29 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "5d8e2b7c4a19"
down_revision: str | Sequence[str] | None = "11c2f92400e8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    # the components actually paid in the segment (prorated), next to the
    # contractual rates in basic/housing/...; null for segments calculated
    # before this column existed
    op.add_column(
        "payslip_segment",
        sa.Column("prorated_pay", postgresql.JSONB(), nullable=True),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("payslip_segment", "prorated_pay")
