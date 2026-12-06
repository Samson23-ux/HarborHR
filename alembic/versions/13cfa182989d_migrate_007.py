"""migrate_007

Revision ID: 13cfa182989d
Revises: 6b318c86e533
Create Date: 2026-12-06 00:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '13cfa182989d'
down_revision: str | Sequence[str] | None = '6b318c86e533'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_index(
        'idx_invites_expires_at_active',
        'invites',
        ['expires_at'],
        unique=False,
        postgresql_where=sa.text("status = 'active'"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(
        'idx_invites_expires_at_active',
        table_name='invites',
        postgresql_where=sa.text("status = 'active'"),
    )
