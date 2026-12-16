import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    UUID,
    DateTime,
    ForeignKey,
    Index,
    PrimaryKeyConstraint,
    String,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.api.models.base import Base

if TYPE_CHECKING:
    from app.api.models.payroll_run import PayrollRun


class RunValueLog(Base):
    __tablename__ = "run_value_log"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID, server_default=text("uuid_generate_v7()")
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID,
        ForeignKey(
            "organizations.id",
            name="run_value_log_organization_fk",
            ondelete="RESTRICT",
        ),
    )
    payroll_run_id: Mapped[uuid.UUID] = mapped_column(
        UUID,
        ForeignKey(
            "payroll_run.id", name="run_value_log_run_id_fk", ondelete="RESTRICT"
        ),
    )
    employee_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID,
        ForeignKey(
            "employees.id", name="run_value_log_employee_fk", ondelete="RESTRICT"
        ),
    )
    previous_values: Mapped[dict | None] = mapped_column(JSONB)
    current_values: Mapped[dict] = mapped_column(JSONB)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID,
        ForeignKey(
            "users.id", name="run_value_log_created_by_fk", ondelete="RESTRICT"
        ),
    )
    reason: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )

    __table_args__ = (
        PrimaryKeyConstraint("id", name="run_value_log_pk"),
        Index("idx_run_value_log_org_id", "organization_id"),
    )


class RunStateLog(Base):
    __tablename__ = "run_state_log"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID, server_default=text("uuid_generate_v7()")
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID,
        ForeignKey(
            "organizations.id",
            name="run_state_log_organization_fk",
            ondelete="RESTRICT",
        ),
    )
    payroll_run_id: Mapped[uuid.UUID] = mapped_column(
        UUID,
        ForeignKey(
            "payroll_run.id", name="run_state_log_run_id_fk", ondelete="RESTRICT"
        ),
    )
    previous_value: Mapped[str | None] = mapped_column(String)
    current_value: Mapped[str] = mapped_column(String)
    # null for worker transitions
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID,
        ForeignKey(
            "users.id", name="run_state_log_created_by_fk", ondelete="RESTRICT"
        ),
    )
    reason: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )

    __table_args__ = (
        PrimaryKeyConstraint("id", name="run_state_log_pk"),
        Index("idx_run_state_log_org_id_event", "organization_id", "created_by", "id"),
        Index("idx_run_state_log_run_id", "payroll_run_id"),
    )

    payroll_run: Mapped[PayrollRun] = relationship("PayrollRun", viewonly=True)
