"""migrate_016

Revision ID: a3f81c5d2e07
Revises: 7c2d9e41b6a3
Create Date: 2026-12-23 14:00:00.000000

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a3f81c5d2e07"
down_revision: str | Sequence[str] | None = "7c2d9e41b6a3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    # runs stored the start date as the period, so the (org, period) unique index
    # only stopped two runs on the same day; a period is a month. If two active
    # runs fall in one month, this update fails on that index: cancel one first
    op.execute(
        "UPDATE payroll_run SET period = date_trunc('month', period)::date "
        "WHERE extract(day FROM period) <> 1"
    )
    op.create_check_constraint(
        "payroll_run_period_day_ck", "payroll_run", "extract(day FROM period) = 1"
    )


def downgrade() -> None:
    """Downgrade schema."""
    # the original start days are not recoverable; periods stay on the 1st
    op.drop_constraint("payroll_run_period_day_ck", "payroll_run", type_="check")
