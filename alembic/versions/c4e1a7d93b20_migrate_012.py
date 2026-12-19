"""migrate_012

Revision ID: c4e1a7d93b20
Revises: 6ccc8f1d4d75
Create Date: 2026-12-19 03:10:00.000000

"""

from collections.abc import Sequence

from alembic import op
from app.rls import disable_rls, enable_rls

# revision identifiers, used by Alembic.
revision: str = "c4e1a7d93b20"
down_revision: str | Sequence[str] | None = "6ccc8f1d4d75"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# users and invites are excluded: login/signup and invite acceptance look rows up
# before an org is known
TENANT_TABLES = (
    "request_idempotency_key",
    "employee_log",
    "adjustment",
    "adjustment_log",
    "payroll_run",
    "payslip",
    "payslip_segment",
    "run_participants",
    "run_one_off_value",
    "run_state_log",
    "run_value_log",
)


def upgrade() -> None:
    """Upgrade schema."""
    for table in TENANT_TABLES:
        enable_rls(table)

    # cross-org cleanup for the worker; runs as the table owner, which bypasses rls
    op.execute("""
        CREATE FUNCTION purge_expired_idempotency_keys() RETURNS integer
        LANGUAGE sql SECURITY DEFINER SET search_path = public AS $$
            WITH deleted AS (
                DELETE FROM request_idempotency_key WHERE expires_at <= now()
                RETURNING 1
            )
            SELECT count(*)::integer FROM deleted
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION purge_expired_idempotency_keys() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION purge_expired_idempotency_keys() TO harbor_app")


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP FUNCTION IF EXISTS purge_expired_idempotency_keys()")

    for table in reversed(TENANT_TABLES):
        disable_rls(table)
