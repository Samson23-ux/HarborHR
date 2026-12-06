from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class RequestIdempotencyKeyBase(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, from_attributes=True)


class IdempotencyKeyInDb(RequestIdempotencyKeyBase):
    organization_id: UUID
    user_id: UUID
    key: str
    request_hash: str
    resource_id: UUID | None = None
    expires_at: datetime
