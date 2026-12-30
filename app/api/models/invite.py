from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    UUID,
    DateTime,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    PrimaryKeyConstraint,
    Text,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.api.models.base import Base
from app.core.enum import InviteStatus

if TYPE_CHECKING:
    from app.api.models.employee import Employee


class Invite(Base):
    __tablename__ = "invites"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID, server_default=text("uuid_generate_v7()")
    )
    employee_id: Mapped[uuid.UUID] = mapped_column(UUID)
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID)
    hashed_token: Mapped[str] = mapped_column(Text, unique=True)
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID,
        ForeignKey("users.id", name="invites_created_by_fk", ondelete="RESTRICT"),
    )
    status: Mapped[InviteStatus] = mapped_column(
        Enum(InviteStatus, values_callable=lambda e: [m.value for m in e]),
        default=InviteStatus.ACTIVE,
    )
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )

    employee: Mapped[Employee] = relationship("Employee", viewonly=True)

    __table_args__ = (
        PrimaryKeyConstraint("id", name="invites_pk"),
        ForeignKeyConstraint(
            ["employee_id", "organization_id"],
            ["employees.id", "employees.organization_id"],
            ondelete="RESTRICT",
            name="invite_employee_org_fk",
        ),
        Index(
            "idx_invites_active",
            "employee_id",
            unique=True,
            postgresql_where=(status == InviteStatus.ACTIVE),
        ),
        Index(
            "idx_invites_expires_at_active",
            "expires_at",
            postgresql_where=(status == InviteStatus.ACTIVE),
        ),
        Index("idx_invites_org_expires_at", "organization_id", "expires_at"),
    )
