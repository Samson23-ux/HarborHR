from typing import Any

from app.api.models.adjustment import Adjustment
from app.api.repo.base import BaseRepository
from app.api.schemas.adjustment import AdjustmentBase
from app.utils import parse_iso_datetime


class AdjustmentRepository(BaseRepository[AdjustmentBase, Adjustment]):
    model = Adjustment

    SORT_FIELDS = ["created_at"]  # noqa: RUF012

    def _entity_to_model(self, entity: AdjustmentBase) -> Adjustment:
        return Adjustment(**entity.model_dump())

    def _get_filters(self, **filters) -> list[Any]:
        filter_conditions = []

        if "id" in filters:
            filter_conditions.append(self.model.id == filters["id"])
        if "organization_id" in filters:
            filter_conditions.append(
                self.model.organization_id == filters["organization_id"]
            )
        if "employee_id" in filters:
            filter_conditions.append(self.model.employee_id == filters["employee_id"])
        if "payroll_run_id" in filters:
            filter_conditions.append(
                self.model.payroll_run_id == filters["payroll_run_id"]
            )
        if "applied_in_run_id" in filters:
            filter_conditions.append(
                self.model.applied_in_run_id == filters["applied_in_run_id"]
            )
        if "component_type" in filters:
            filter_conditions.append(
                self.model.component_type == filters["component_type"]
            )
        if "status" in filters:
            filter_conditions.append(self.model.status == filters["status"])

        return filter_conditions

    def _get_sort_fields(self, sort):
        sortable_fields = {"created_at": self.model.created_at}

        column = sortable_fields.get(sort)

        if not column:
            sort_field = "created_at"
            column = self.model.created_at
        else:
            sort_field = sort

        return self.SORT_FIELDS, column, sort_field

    def _parse_cursor_value(self, val):
        is_valid = True

        if isinstance(val, str) and val.endswith("+00:00"):
            val = parse_iso_datetime(val)
            is_valid = val is not None

        return is_valid, val
