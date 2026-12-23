"""migrate_015

Revision ID: 7c2d9e41b6a3
Revises: 4ae923c4d946
Create Date: 2026-12-23 10:00:00.000000

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "7c2d9e41b6a3"
down_revision: str | Sequence[str] | None = "4ae923c4d946"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    # cross-org lookup for the recovery task; payroll_run is under rls, so the
    # worker cannot see other orgs' runs. Runs as the table owner and only
    # returns ids: each run is then locked and updated under its own org
    op.execute("""
        CREATE FUNCTION calculating_runs()
        RETURNS TABLE (id uuid, organization_id uuid, last_enqueued_at timestamptz)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
            SELECT id, organization_id, last_enqueued_at
            FROM payroll_run
            WHERE computation_status = 'calculating'
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION calculating_runs() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION calculating_runs() TO harbor_app")


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP FUNCTION IF EXISTS calculating_runs()")
