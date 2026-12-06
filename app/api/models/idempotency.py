import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    UUID,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.api.models.base import Base


class RequestIdempotencyKey(Base):
    __tablename__ = "request_idempotency_key"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID, server_default=text("uuid_generate_v7()")
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID,
        ForeignKey(
            "organizations.id",
            name="idempotency_key_organization_fk",
            ondelete="RESTRICT",
        ),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID,
        ForeignKey("users.id", name="idempotency_key_user_fk", ondelete="RESTRICT"),
    )
    key: Mapped[str] = mapped_column(String)
    # hash of method + route + canonical body
    request_hash: Mapped[str] = mapped_column(Text)
    response_status: Mapped[int | None] = mapped_column(Integer)
    response_body: Mapped[dict | None] = mapped_column(JSONB)
    resource_id: Mapped[uuid.UUID | None] = mapped_column(UUID)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        PrimaryKeyConstraint("id", name="idempotency_key_pk"),
        Index("idx_idempotency_key_expires_at", "expires_at"),
        UniqueConstraint("organization_id", "key", name="idempotency_org_key_unique"),
    )
