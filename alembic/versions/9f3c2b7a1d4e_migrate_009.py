"""migrate_009

Revision ID: 9f3c2b7a1d4e
Revises: 090c01c0b56d
Create Date: 2026-12-16 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "9f3c2b7a1d4e"
down_revision: str | Sequence[str] | None = "090c01c0b56d"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.alter_column(
        "run_value_log",
        "created_by",
        existing_type=sa.UUID(),
        nullable=True,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.alter_column(
        "run_value_log",
        "created_by",
        existing_type=sa.UUID(),
        nullable=False,
    )
