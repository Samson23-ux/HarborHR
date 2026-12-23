"""migrate_014

Revision ID: 4ae923c4d946
Revises: ec031471309e
Create Date: 2026-12-21 13:10:00.000000

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "4ae923c4d946"
down_revision: str | Sequence[str] | None = "ec031471309e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    # InviteStatus.REVOKED became REJECTED in code without a migration
    op.execute("ALTER TYPE invitestatus RENAME VALUE 'revoked' TO 'rejected'")


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("ALTER TYPE invitestatus RENAME VALUE 'rejected' TO 'revoked'")
