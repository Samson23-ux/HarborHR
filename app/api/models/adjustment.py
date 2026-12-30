import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import (
    UUID,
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
from app.core.enum import AdjustmentComponent, AdjustmentStatus, AdjustmentType


class Adjustment(Base):
    __tablename__ = "adjustment"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID, server_default=text("uuid_generate_v7()")
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID)
    employee_id: Mapped[uuid.UUID] = mapped_column(UUID)
    payroll_run_id: Mapped[uuid.UUID] = mapped_column(
        UUID,
        ForeignKey("payroll_run.id", name="adjustment_run_id_fk", ondelete="RESTRICT"),
    )
    applied_in_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID,
        ForeignKey(
            "payroll_run.id", name="adjustment_applied_in_run_fk", ondelete="RESTRICT"
        ),
    )
    adjustment_type: Mapped[AdjustmentType] = mapped_column(
        Enum(AdjustmentType, values_callable=lambda e: [m.value for m in e])
    )
    component_type: Mapped[AdjustmentComponent] = mapped_column(
        Enum(AdjustmentComponent, values_callable=lambda e: [m.value for m in e]),
    )
    amount: Mapped[Decimal] = mapped_column(Numeric(precision=14, scale=2))
    status: Mapped[AdjustmentStatus] = mapped_column(
        Enum(AdjustmentStatus, values_callable=lambda e: [m.value for m in e]),
        default=AdjustmentStatus.PENDING,
    )
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID,
        ForeignKey("users.id", name="adjustment_created_by_fk", ondelete="RESTRICT"),
    )
    reason: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )

    __table_args__ = (
        PrimaryKeyConstraint("id", name="adjustment_pk"),
        ForeignKeyConstraint(
            ["employee_id", "organization_id"],
            ["employees.id", "employees.organization_id"],
            ondelete="RESTRICT",
            name="adjustment_employee_org_fk",
        ),
        Index("idx_adjustment_org_run_id", "organization_id", "payroll_run_id"),
        Index("idx_adjustments_org_status", "organization_id", "status"),
        Index(
            "idx_adjustments_org_applied_in_run", "organization_id", "applied_in_run_id"
        ),
        UniqueConstraint(
            "employee_id",
            "payroll_run_id",
            "component_type",
            name="employee_run_adjustment_uq",
        ),
    )


class AdjustmentLog(Base):
    __tablename__ = "adjustment_log"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID, server_default=text("uuid_generate_v7()")
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID)
    adjustment_id: Mapped[uuid.UUID] = mapped_column(UUID)
    employee_id: Mapped[uuid.UUID] = mapped_column(
        UUID,
        ForeignKey(
            "employees.id", name="adjustment_log_employee_fk", ondelete="RESTRICT"
        ),
    )
    previous_values: Mapped[dict | None] = mapped_column(JSONB)
    current_values: Mapped[dict] = mapped_column(JSONB)
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID,
        ForeignKey(
            "users.id", name="adjustment_log_created_by_fk", ondelete="RESTRICT"
        ),
    )
    reason: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )

    __table_args__ = (
        PrimaryKeyConstraint("id", name="adjustment_log_pk"),
        ForeignKeyConstraint(
            ["employee_id", "organization_id"],
            ["employees.id", "employees.organization_id"],
            ondelete="RESTRICT",
            name="adjustment_log_employee_org_fk",
        ),
        Index("idx_adjustment_log_org_id", "organization_id"),
        Index("idx_adjustment_log_adjustment_id", "adjustment_id"),
    )
