from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AliasPath, BaseModel, ConfigDict, EmailStr, Field, model_validator

from app.api.schemas.pagination import ListQuery
from app.core.enum import Role

SORT_FIELDS = Literal[
    "first_name",
    "-first_name",
    "last_name",
    "-last_name",
    "created_at",
    "-created_at",
    "updated_at",
    "-updated_at",
]
EMPLOYEE_ROLE = Literal[Role.ADMIN, Role.PAYROLL_OFFICER, Role.EMPLOYEE]

BASE_PAY = Annotated[Decimal, Field(..., gt=0, max_digits=14, decimal_places=2)]
ADDITIONAL_PAY = Annotated[
    Decimal | None, Field(default=None, gt=0, max_digits=14, decimal_places=2)
]
CREATE_EMPLOYEE_NAME = Annotated[str, Field(..., min_length=1, max_length=128)]
UPDATE_EMPLOYEE_NAME = Annotated[
    str | None, Field(default=None, min_length=1, max_length=128)
]


class Base(BaseModel):
    model_config = ConfigDict(
        str_strip_whitespace=True, from_attributes=True, populate_by_name=True
    )


class EmployeeListQuery(ListQuery):
    details: bool = False
    is_active: bool | None = None
    sort: SORT_FIELDS = "-created_at"


class EmployeeSearchQuery(EmployeeListQuery):
    q: str = Field(..., description="Search employees by first_name or last_name")


class EmploymentPeriod(Base):
    start_date: date
    end_date: date | None = None

    @model_validator(mode="after")
    def validate_employment_period(self) -> Self:
        if self.end_date and self.start_date > self.end_date:
            raise ValueError("start_date must be on or before end_date")
        return self


class EmploymentPeriodUpdate(Base):
    end_date: date


class EmployeePay(Base):
    basic: BASE_PAY
    housing: BASE_PAY
    transport: BASE_PAY
    other_allowance: ADDITIONAL_PAY
    other_deduction: ADDITIONAL_PAY
    effective_from: date


class EmployeePayInDb(EmployeePay):
    employee_id: UUID
    organization_id: UUID
    created_by: UUID


class EmployeePayVoid(Base):
    reason: str = Field(..., min_length=1, max_length=500)


class EmployeeBase(Base):
    first_name: CREATE_EMPLOYEE_NAME
    last_name: CREATE_EMPLOYEE_NAME
    email: EmailStr | None = None


class EmployeeCreate(EmployeeBase):
    user_id: UUID | None = None
    role: EMPLOYEE_ROLE
    employment_period: EmploymentPeriod
    employee_pay: EmployeePay


class EmployeeUpdate(Base):
    first_name: UPDATE_EMPLOYEE_NAME
    last_name: UPDATE_EMPLOYEE_NAME


class EmployeeInDb(EmployeeBase):
    id: UUID
    # always the caller's org, never taken from the request
    organization_id: UUID
    role_id: UUID


# Response


class EmploymentPeriodResponse(Base):
    id: UUID
    employee_id: UUID
    organization_id: UUID
    start_date: date
    end_date: date | None = None
    created_at: datetime


class EmploymentPeriodRange(BaseModel):
    start: date
    end: date


class EmployeePayResponse(Base):
    id: UUID
    employee_id: UUID
    organization_id: UUID
    basic: Decimal
    housing: Decimal
    transport: Decimal
    other_allowance: Decimal | None = None
    other_deduction: Decimal | None = None
    version: int
    effective_from: date
    created_by: UUID
    voided_by: UUID | None = None
    voided_reason: str | None = None
    voided_at: datetime | None = None
    created_at: datetime


class EmployeeResponse(Base):
    id: UUID
    first_name: str
    last_name: str
    email: EmailStr | None = None
    role: Role = Field(..., validation_alias=AliasPath("role", "name"))
    organization_id: UUID
    is_active: bool
    updated_at: datetime | None = None
    created_at: datetime


class EmployeeResponseWithDetails(EmployeeResponse):
    employment_period: list[EmploymentPeriodResponse]
    employee_pay: list[EmployeePayResponse]
