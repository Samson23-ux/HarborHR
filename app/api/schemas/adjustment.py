from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.core.enum import AdjustmentComponent, AdjustmentStatus


class AdjustmentBase(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, from_attributes=True)


class AdjustmentResponse(AdjustmentBase):
    id: UUID
    organization_id: UUID
    employee_id: UUID
    payroll_run_id:UUID
    applied_in_run_id: UUID | None = None
    component_type: AdjustmentComponent
    amount: Decimal
    status: AdjustmentStatus
    created_by: UUID
    reason: str
    created_at: datetime
