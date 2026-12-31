import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import (
    UUID,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Numeric,
    PrimaryKeyConstraint,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.api.models.base import Base
from app.core.enum import ComputationStatus, PayrollRunStatus


class PayrollRun(Base):
    __tablename__ = "payroll_run"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID, server_default=text("uuid_generate_v7()")
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID,
        ForeignKey(
            "organizations.id", name="payroll_run_organization_fk", ondelete="RESTRICT"
        ),
    )
    period: Mapped[date] = mapped_column(Date)
    statutory_rule_id: Mapped[uuid.UUID] = mapped_column(
        UUID,
        ForeignKey(
            "statutory_rules.id",
            name="payroll_run_statutory_rules_fk",
            ondelete="RESTRICT",
        ),
    )
    run_summary: Mapped[dict | None] = mapped_column(JSONB)
    # the segments' prorated pay summed per component when the run is calculated
    prorated_pay: Mapped[dict | None] = mapped_column(JSONB)
    run_status: Mapped[PayrollRunStatus] = mapped_column(
        Enum(PayrollRunStatus, values_callable=lambda e: [m.value for m in e]),
        default=PayrollRunStatus.DRAFT,
    )
    computation_status: Mapped[ComputationStatus] = mapped_column(
        Enum(ComputationStatus, values_callable=lambda e: [m.value for m in e]),
        default=ComputationStatus.CALCULATING,
    )
    payment_reference: Mapped[str | None] = mapped_column(String)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_enqueued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )

    __table_args__ = (
        PrimaryKeyConstraint("id", name="payroll_run_pk"),
        CheckConstraint(
            text("extract(day FROM period) = 1"), name="payroll_run_period_day_ck"
        ),
        Index(
            "idx_payroll_run_period",
            "organization_id",
            "period",
            unique=True,
            postgresql_where=(run_status != PayrollRunStatus.CANCELLED),
        ),
        Index("idx_payroll_run_id_org_id", "organization_id", "id"),
        Index("idx_payroll_run_status_org_id", "run_status", "organization_id", "period"),
        Index("idx_payroll_run_statutory_rule", "statutory_rule_id"),
    )


class RunOneOffValue(Base):
    __tablename__ = "run_one_off_value"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID, server_default=text("uuid_generate_v7()")
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID)
    payroll_run_id: Mapped[uuid.UUID] = mapped_column(
        UUID,
        ForeignKey("payroll_run.id", name="run_one_off_run_id_fk", ondelete="RESTRICT"),
    )
    employee_id: Mapped[uuid.UUID] = mapped_column(UUID)
    bonus: Mapped[Decimal | None] = mapped_column(Numeric(precision=14, scale=2))
    reimbursement: Mapped[Decimal | None] = mapped_column(
        Numeric(precision=14, scale=2)
    )
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID,
        ForeignKey("users.id", name="run_one_off_created_by_fk", ondelete="RESTRICT"),
    )
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )

    __table_args__ = (
        PrimaryKeyConstraint("id", name="run_one_off_pk"),
        ForeignKeyConstraint(
            ["employee_id", "organization_id"],
            ["employees.id", "employees.organization_id"],
            ondelete="RESTRICT",
            name="one_off_employee_org_fk",
        ),
        Index("idx_run_one_off_value_org_id_run", "organization_id", "payroll_run_id"),
        UniqueConstraint("payroll_run_id", "employee_id", name="run_one_off_unique"),
    )
