from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.api.schemas.pagination import ListQuery
from app.core.enum import LineItemCategory

SORT_FIELDS = Literal["created_at", "-created_at", "updated_at", "-updated_at"]


class PayslipBase(BaseModel):
    model_config = ConfigDict(from_attributes=True, str_strip_whitespace=True)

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
    adjustments: list[dict] | None = None


class PayslipListQuery(ListQuery):
    sort: SORT_FIELDS = "-created_at"


class PayslipInDb(PayslipBase):
    pass


class PayslipResponse(PayslipBase):
    updated_at: datetime | None = None
    created_at: datetime


class PayslipSegmentBase(BaseModel):
    model_config = ConfigDict(from_attributes=True, str_strip_whitespace=True)

    organization_id: UUID
    payslip_id: UUID
    segment_num: int
    employee_pay_id: UUID
    days_paid: int
    basic: Decimal
    housing: Decimal
    transport: Decimal
    other_allowance: Decimal
    prorated_pay: dict[str, Decimal] | None = None
    gross: Decimal
    pensionable_pay: Decimal
    annual_gross: Decimal
    relief: Decimal
    annual_taxable_without_one_off: Decimal
    annual_taxable_with_one_off: Decimal | None = None
    annual_tax: Decimal | None = None
    one_off_tax: Decimal | None = None
    monthly_paye: Decimal


class PayslipSegmentInDb(PayslipSegmentBase):
    pass


class PayslipSegmentResponse(PayslipSegmentBase):
    id: UUID
    created_at: datetime


class PayslipLineItem(BaseModel):
    """One line of a payslip, ready to display: earnings add up to gross (plus
    reimbursements), and earnings minus deductions is the net pay"""

    code: str
    label: str
    category: LineItemCategory
    amount: Decimal


class PayslipResponseWithSegment(PayslipResponse):
    segments: list[PayslipSegmentResponse] | list
    line_items: list[PayslipLineItem] = []
