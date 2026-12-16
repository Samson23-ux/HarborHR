from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.api.schemas.pagination import ListQuery
from app.core.enum import (
    AdjustmentComponent,
    AdjustmentStatus,
    AdjustmentType,
)

SORT_FIELDS = Literal["created_at", "-created_at"]


class AdjustmentBase(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, from_attributes=True)


class AdjustmentCreate(AdjustmentBase):
    employee_id: UUID
    payroll_run_id: UUID
    component_type: AdjustmentComponent
    adjustment_type: AdjustmentType
    amount: Decimal = Field(..., gt=0, max_digits=14, decimal_places=2)
    reason: str = Field(..., min_length=1, max_length=500)


class AdjustmentInDb(AdjustmentCreate):
    id: UUID
    organization_id: UUID
    created_by: UUID
    status: AdjustmentStatus = AdjustmentStatus.PENDING


class AdjustmentListQuery(ListQuery):
    employee_id: UUID | None = None
    payroll_run_id: UUID | None = None
    applied_in_run_id: UUID | None = None
    component_type: AdjustmentComponent | None = None
    status: AdjustmentStatus | None = None
    sort: SORT_FIELDS = "-created_at"


class AdjustmentResponse(AdjustmentBase):
    id: UUID
    organization_id: UUID
    employee_id: UUID
    payroll_run_id: UUID
    applied_in_run_id: UUID | None = None
    component_type: AdjustmentComponent
    adjustment_type: AdjustmentType
    amount: Decimal
    status: AdjustmentStatus
    created_by: UUID
    reason: str
    created_at: datetime
