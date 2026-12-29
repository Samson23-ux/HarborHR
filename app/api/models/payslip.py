import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import (
    UUID,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    PrimaryKeyConstraint,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.api.models.base import Base


class Payslip(Base):
    __tablename__ = "payslip"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID, server_default=text("uuid_generate_v7()")
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID)
    payroll_run_id: Mapped[uuid.UUID] = mapped_column(
        UUID,
        ForeignKey("payroll_run.id", name="payslip_run_id_fk", ondelete="RESTRICT"),
    )
    employee_id: Mapped[uuid.UUID] = mapped_column(UUID)
    gross: Mapped[Decimal] = mapped_column(Numeric(precision=14, scale=2))
    pensionable_pay: Mapped[Decimal] = mapped_column(Numeric(precision=14, scale=2))
    employee_pension: Mapped[Decimal] = mapped_column(Numeric(precision=14, scale=2))
    employer_pension: Mapped[Decimal] = mapped_column(Numeric(precision=14, scale=2))
    bonus: Mapped[Decimal | None] = mapped_column(Numeric(precision=14, scale=2))
    reimbursement: Mapped[Decimal | None] = mapped_column(
        Numeric(precision=14, scale=2)
    )
    adjustments_total: Mapped[Decimal | None] = mapped_column(
        Numeric(precision=14, scale=2)
    )
    other_deduction: Mapped[Decimal | None] = mapped_column(
        Numeric(precision=14, scale=2)
    )
    monthly_paye: Mapped[Decimal] = mapped_column(Numeric(precision=14, scale=2))
    net_pay: Mapped[Decimal] = mapped_column(Numeric(precision=14, scale=2))
    adjustments: Mapped[list[dict] | None] = mapped_column(JSONB)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )

    segments: Mapped[list["PayslipSegment"]] = relationship(  # noqa: UP037
        "PayslipSegment", viewonly=True
    )

    __table_args__ = (
        PrimaryKeyConstraint("id", name="payslip_pk"),
        ForeignKeyConstraint(
            ["employee_id", "organization_id"],
            ["employees.id", "employees.organization_id"],
            ondelete="RESTRICT",
            name="payslip_employee_org_fk",
        ),
        Index("idx_payslip_org_id_run", "organization_id", "payroll_run_id"),
        Index("idx_payslip_payroll_run_fk", "payroll_run_id"),
        UniqueConstraint(
            "payroll_run_id", "employee_id", name="payslip_run_employee_unique"
        ),
    )


class PayslipSegment(Base):
    __tablename__ = "payslip_segment"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID, server_default=text("uuid_generate_v7()")
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID,
        ForeignKey(
            "organizations.id",
            name="payslip_segment_organization_fk",
            ondelete="RESTRICT",
        ),
    )
    payslip_id: Mapped[uuid.UUID] = mapped_column(
        UUID,
        ForeignKey(
            "payslip.id", name="payslip_segment_payslip_fk", ondelete="RESTRICT"
        ),
    )
    segment_num: Mapped[int] = mapped_column(Integer)
    employee_pay_id: Mapped[uuid.UUID] = mapped_column(
        UUID,
        ForeignKey(
            "employee_pay.id",
            name="payslip_segment_employee_pay_fk",
            ondelete="RESTRICT",
        ),
    )
    days_paid: Mapped[int] = mapped_column(Integer)
    basic: Mapped[Decimal] = mapped_column(Numeric(precision=14, scale=2))
    housing: Mapped[Decimal] = mapped_column(Numeric(precision=14, scale=2))
    transport: Mapped[Decimal] = mapped_column(Numeric(precision=14, scale=2))
    other_allowance: Mapped[Decimal] = mapped_column(Numeric(precision=14, scale=2))
    # what was actually paid for each component in this segment
    prorated_pay: Mapped[dict | None] = mapped_column(JSONB)
    gross: Mapped[Decimal] = mapped_column(Numeric(precision=14, scale=2))
    pensionable_pay: Mapped[Decimal] = mapped_column(Numeric(precision=14, scale=2))
    annual_gross: Mapped[Decimal] = mapped_column(Numeric(precision=14, scale=2))
    relief: Mapped[Decimal] = mapped_column(Numeric(precision=14, scale=2))
    annual_taxable_without_one_off: Mapped[Decimal] = mapped_column(
        Numeric(precision=14, scale=2)
    )
    annual_taxable_with_one_off: Mapped[Decimal | None] = mapped_column(
        Numeric(precision=14, scale=2)
    )
    annual_tax: Mapped[Decimal] = mapped_column(Numeric(precision=14, scale=2))
    one_off_tax: Mapped[Decimal | None] = mapped_column(Numeric(precision=14, scale=2))
    monthly_paye: Mapped[Decimal] = mapped_column(Numeric(precision=14, scale=2))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )

    __table_args__ = (
        PrimaryKeyConstraint("id", name="payslip_segment_pk"),
        Index("idx_payslip_segment_org_id_payslip", "organization_id", "payslip_id"),
        UniqueConstraint(
            "payslip_id", "segment_num", name="payslip_segment_run_unique"
        ),
        CheckConstraint("segment_num > 0", name="payslip_segment_num_ck"),
    )
