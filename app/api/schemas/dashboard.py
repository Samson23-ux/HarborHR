from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, model_validator

from app.core.config import get_settings

MAX_DATE_RANGE = 24
SETTINGS = get_settings()


class DashboardQueryParams(BaseModel):
    from_date: date = Field(..., alias="from")
    to_date: date = Field(..., alias="to")

    @model_validator(mode="after")
    def validate_date_range(self):
        if self.from_date > self.to_date:
            raise ValueError("from must be on or before to")

        today = datetime.now(ZoneInfo(SETTINGS.DEFAULT_TIMEZONE)).date()
        if self.to_date > today:
            raise ValueError("to cannot be a date from the future")

        month_range = (self.to_date.year - self.from_date.year) * 12 + (
            self.to_date.month - self.from_date.month
        )
        if month_range > 24:
            raise ValueError("a maximum of 24 months month range is allowed")
        return self


class DashboardBase(BaseModel):
    total_payslips: int  # headcount
    total_gross: Decimal
    total_employee_pension: Decimal
    total_employer_pension: Decimal
    total_paye: Decimal
    total_net: Decimal
    employer_cost: Decimal  # (employer pension + gross)


class Headline(DashboardBase):
    pass


class Change(BaseModel):
    change: Decimal
    change_percent: Decimal


class PayrollChange(BaseModel):
    total_payslips: Change
    total_gross: Change
    total_net: Change
    total_paye: Change
    employer_cost: Change  # (employer pension + gross)


class PayrollTrendPerMonth(DashboardBase):
    month: date
    has_run: bool


class EmployeeActivity(BaseModel):
    month: date
    joiners: int
    leavers: int
    active_at_month_end: int


class PendingWork(BaseModel):
    open_runs: int
    active_invites: int
    pending_adjustments: int


class NetPayBand(BaseModel):
    lower_bound: Decimal
    upper_bound: Decimal
    employee_count: int


class NetPayDistribution(BaseModel):
    pay_bands: list[NetPayBand]
    average_net: Decimal
    median_net: Decimal


class CostBreakdown(BaseModel):
    basic: Decimal
    housing: Decimal
    transport: Decimal
    other_allowance: Decimal
    bonus: Decimal
    reimbursement: Decimal
    adjustments: Decimal
    employer_pension: Decimal


class DashboardResponse(BaseModel):
    headline: Headline
    payroll_change: PayrollChange
    payroll_trend: list[PayrollTrendPerMonth]
    employee_activity: dict[str, EmployeeActivity]
    cost_breakdown: CostBreakdown
    net_pay_distribution: NetPayDistribution
    pending_work: PendingWork
