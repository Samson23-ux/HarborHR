from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.api.schemas.pagination import ListQuery

SORT_FIELDS = Literal["created_at", "-created_at", "updated_at", "-updated_at"]


class PayslipBase(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class PayslipListQuery(ListQuery):
    sort: SORT_FIELDS = "-created_at"


class PayslipResponse(PayslipBase):
    id: UUID
    organization_id: UUID
    payroll_run_id: UUID
    employee_id: UUID
    gross: Decimal
    pensionable_pay: Decimal
    employee_pension: Decimal
    employer_pension: Decimal
    bonus: Decimal | None = None
    reimbursement: Decimal | None = None
    adjustments_total: Decimal | None = None
    other_deduction: Decimal | None = None
    monthly_paye: Decimal
    net_pay: Decimal
    updated_at: datetime | None = None
    created_at: datetime


class PayslipSegmentBase(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class PayslipSegmentResponse(PayslipSegmentBase):
    id: UUID
    organization_id: UUID
    payslip_id: UUID
    segment_num: int
    employee_pay_id: UUID
    days_paid: int
    basic: Decimal
    housing: Decimal
    transport: Decimal
    other_allowance: Decimal
    gross: Decimal
    pensionable_pay: Decimal
    annual_gross: Decimal
    relief: Decimal
    annual_taxable_without_bonus: Decimal
    annual_taxable_with_bonus: Decimal | None = None
    annual_tax: Decimal | None = None
    bonus_tax: Decimal | None = None
    monthly_paye: Decimal
    created_at: datetime


class PayslipResponseWithSegment(PayslipResponse):
    segments: list[PayslipSegmentResponse] | list
