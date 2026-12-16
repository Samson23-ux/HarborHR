from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.api.models.adjustment import Adjustment, AdjustmentLog
from app.api.repo.base import BaseRepository
from app.api.schemas.adjustment import (
    AdjustmentBase,
    AdjustmentInDb,
    AdjustmentListQuery,
)
from app.api.schemas.log import LogBase
from app.core.enum import AdjustmentStatus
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

    async def get_adjustments(self, list_query: AdjustmentListQuery, **filters) -> dict:
        filter_conditions = self._get_filters(**filters)
        stmt = select(self.model).where(*filter_conditions)
        return await self.sort_and_paginate(stmt, list_query)

    async def create_adjustment(self, adjustment: AdjustmentInDb) -> Adjustment | None:
        stmt = (
            pg_insert(self.model)
            .values(**adjustment.model_dump())
            .on_conflict_do_nothing(
                index_elements=["employee_id", "payroll_run_id", "component_type"],
            )
            .returning(self.model)
        )

        res = await self.async_session.execute(stmt)
        return res.scalar()

    async def get_pending_adjustments(
        self, *, organization_id: UUID
    ) -> Sequence[Adjustment]:
        stmt = select(self.model).where(
            self.model.organization_id == organization_id,
            self.model.status == AdjustmentStatus.PENDING,
        )

        res = await self.async_session.execute(stmt)
        return res.scalars().all()

    async def mark_adjustments_applied(
        self, *, organization_id: UUID, ids: list[UUID], run_id: UUID
    ) -> None:
        if not ids:
            return

        stmt = (
            update(self.model)
            .where(
                self.model.organization_id == organization_id,
                self.model.id.in_(ids),
                self.model.status == AdjustmentStatus.PENDING,
            )
            .values(status=AdjustmentStatus.APPLIED, applied_in_run_id=run_id)
        )

        await self.async_session.execute(stmt)


class AdjustmentLogRepository(BaseRepository[LogBase, AdjustmentLog]):
    model = AdjustmentLog

    def _entity_to_model(self, entity):
        return AdjustmentLog(**entity.model_dump())

    def _get_filters(self, **filters):
        return super()._get_filters(**filters)

    def _get_sort_fields(self, sort):
        return super()._get_sort_fields(sort)

    def _parse_cursor_value(self, val):
        return super()._parse_cursor_value(val)
