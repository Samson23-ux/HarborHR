import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    UUID,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    PrimaryKeyConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.api.models.base import Base
from app.core.enum import ParticipantAction


class RunParticipant(Base):
    __tablename__ = "run_participants"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID, server_default=text("uuid_generate_v7()")
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID,
        ForeignKey(
            "organizations.id",
            name="run_participants_organization_fk",
            ondelete="RESTRICT",
        ),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID,
        ForeignKey("users.id", name="run_participants_user_id_fk", ondelete="RESTRICT"),
    )
    payroll_run_id: Mapped[uuid.UUID] = mapped_column(
        UUID,
        ForeignKey(
            "payroll_run.id", name="run_participants_run_id_fk", ondelete="RESTRICT"
        ),
    )
    action: Mapped[ParticipantAction] = mapped_column(
        Enum(ParticipantAction, values_callable=lambda e: [m.value for m in e]),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )

    __table_args__ = (
        PrimaryKeyConstraint("id", name="run_participants_pk"),
        Index("idx_run_participants_org_id", "organization_id"),
        Index("idx_run_participants_run_user", "payroll_run_id", "user_id"),
    )
