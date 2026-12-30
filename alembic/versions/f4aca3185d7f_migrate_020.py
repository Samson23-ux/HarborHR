"""migrate_020

Revision ID: f4aca3185d7f
Revises: 776ec3541f05
Create Date: 2026-12-30 15:00:00.000000

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f4aca3185d7f"
down_revision: str | Sequence[str] | None = "776ec3541f05"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    # the index no longer includes status
    op.execute(
        "ALTER INDEX idx_invites_status_org_id RENAME TO idx_invites_org_expires_at"
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.execute(
        "ALTER INDEX idx_invites_org_expires_at RENAME TO idx_invites_status_org_id"
    )
