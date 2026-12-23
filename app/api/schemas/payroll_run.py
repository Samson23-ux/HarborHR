from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.api.schemas.adjustment import AdjustmentResponse
from app.api.schemas.pagination import ListQuery
from app.api.schemas.statutory_rules import StatutoryRuleResponse
from app.core.enum import ComputationStatus, ParticipantAction, PayrollRunStatus

SORT_FIELDS = Literal[
    "created_at",
    "-created_at",
    "updated_at",
    "-updated_at",
    "period",
    "-period",
    "started_at",
    "-started_at",
    "ended_at",
    "-ended_at",
    "last_enqueued_at",
    "-last_enqueued_at",
]


class PayrollRunBase(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, from_attributes=True)

    id: UUID
    organization_id: UUID
    period: date
    statutory_rule_id: UUID
    last_enqueued_at: datetime


class RunOneOffValueBase(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, from_attributes=True)

    bonus: Decimal | None = Field(None, gt=0, max_digits=14, decimal_places=2)
    reimbursement: Decimal | None = Field(None, gt=0, max_digits=14, decimal_places=2)


class RunParticipantBase(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, from_attributes=True)


class RunOneOffValueCreate(RunOneOffValueBase):
    employee_id: UUID


class RunOneOffValueInDb(RunOneOffValueCreate):
    organization_id: UUID
    payroll_run_id: UUID
    created_by: UUID


class RunOneOffValueResponse(RunOneOffValueBase):
    id: UUID
    organization_id: UUID
    payroll_run_id: UUID
    employee_id: UUID
    bonus: Decimal | None = None
    reimbursement: Decimal | None = None
    created_by: UUID
    updated_at: datetime | None = None
    created_at: datetime


class RunParticipantInDb(RunParticipantBase):
    organization_id: UUID
    user_id: UUID
    payroll_run_id: UUID
    action: ParticipantAction


class RunParticipantResponse(RunParticipantBase):
    id: UUID
    organization_id: UUID
    user_id: UUID
    payroll_run_id: UUID
    action: ParticipantAction
    created_at: datetime


class RunParticipantListQuery(ListQuery):
    action: ParticipantAction | None = None
    user_id: UUID | None = None
    sort: Literal["created_at", "-created_at"] = "-created_at"


class PayrollRunListQuery(ListQuery):
    run_status: PayrollRunStatus | None = None
    computation_status: ComputationStatus | None = None
    period: date | None = None
    sort: SORT_FIELDS = "-created_at"


class PayrollRunCreate(BaseModel):
    employees_one_off_value: list[RunOneOffValueCreate] | None = None


class PayrollRunSendBack(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    reason: str = Field(..., min_length=8, max_length=128)


class PayrollRunMarkPaid(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    payment_reference: str = Field(..., min_length=1, max_length=128)


class PayrollRunInDb(PayrollRunBase):
    pass


class PayrollRunResponse(PayrollRunBase):
    run_status: PayrollRunStatus
    computation_status: ComputationStatus
    payment_reference: str | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    updated_at: datetime | None = None
    created_at: datetime


class PayrollRunWithDetails(PayrollRunResponse):
    run_summary: PayrollRunSummary | dict
    statutory_rule: StatutoryRuleResponse
    adjustments: list[AdjustmentResponse] | list
    one_off_values: list[RunOneOffValueResponse] | list


class SkippedEmployee(BaseModel):
    employee_id: UUID
    reason: str


class PayrollRunSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    total_payslips: int
    total_gross: Decimal
    total_employee_pension: Decimal
    total_employer_pension: Decimal
    total_paye: Decimal
    total_deductions: Decimal  # (employee pension + PAYE + other deductions)
    total_net: Decimal
    # defaults so summaries saved before this field still validate
    skipped_employees: list[SkippedEmployee] = Field(default_factory=list)


class PayrollRunSummaryItem(PayrollRunSummary):
    run_id: UUID
    period: date
    run_status: PayrollRunStatus


class PayrollRunRemittance(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    run_id: UUID
    period: date
    run_status: PayrollRunStatus
    statutory_rule_id: UUID
    payslip_count: int
    total_paye: Decimal
    total_employee_pension: Decimal
    total_employer_pension: Decimal
    total_pension: Decimal
    total_remittance: Decimal
