from uuid import UUID

from pydantic import BaseModel, ConfigDict


class LogBase(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    reason: str
    organization_id: UUID
    created_by: UUID | None = None


class MultipleValueLog(LogBase):
    current_values: dict
    employee_id: UUID | None = None
    previous_values: dict | None = None


class RunLogInDb(LogBase):
    payroll_run_id: UUID


class EmployeeLogInDb(MultipleValueLog):
    pass


class AdjustmentLogInDb(MultipleValueLog):
    adjustment_id: UUID
    employee_id: UUID


class RunValueLogInDb(RunLogInDb, MultipleValueLog):
    pass


class RunStateLogInDb(RunLogInDb):
    id: UUID
    current_value: str
    previous_value: str | None = None
