from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import insert, select
from sqlalchemy.orm import selectinload

from app.api.models.payslip import Payslip, PayslipSegment
from app.api.repo.base import BaseRepository
from app.api.schemas.payslip import PayslipBase, PayslipListQuery, PayslipSegmentBase
from app.utils import parse_iso_datetime


class PayslipRepository(BaseRepository[PayslipBase, Payslip]):
    model = Payslip

    SORT_FIELDS = ["created_at"]  # noqa: RUF012

    def _entity_to_model(self, entity: PayslipBase) -> Payslip:
        return Payslip(**entity.model_dump())

    def _get_filters(self, **filters) -> list[Any]:
        filter_conditions = []

        if "id" in filters:
            filter_conditions.append(self.model.id == filters["id"])
        if "organization_id" in filters:
            filter_conditions.append(
                self.model.organization_id == filters["organization_id"]
            )
        if "payroll_run_id" in filters:
            filter_conditions.append(
                self.model.payroll_run_id == filters["payroll_run_id"]
            )
        if "employee_id" in filters:
            filter_conditions.append(self.model.employee_id == filters["employee_id"])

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

    async def get_negative_net_pay(self, **filters) -> Sequence[UUID]:
        stmt = select(self.model.employee_id).where(
            *(self._get_filters(**filters)), self.model.net_pay < 0
        )

        res = await self.async_session.execute(stmt)
        return res.scalars().all()

    async def get_payslips(
        self, list_query: PayslipListQuery, **filters
    ) -> dict:
        stmt = (
            select(self.model)
            .where(*(self._get_filters(**filters)))
            .options(selectinload(self.model.segments))
        )

        return self.sort_and_paginate(stmt, list_query)

    def _create_payslips(self, slips: list[dict]):
        self.sync_session.execute(insert(self.model, slips))


class PayslipSegmentRepository(BaseRepository[PayslipSegmentBase, PayslipSegment]):
    model = PayslipSegment

    def _entity_to_model(self, entity: PayslipSegmentBase) -> PayslipSegment:
        return PayslipSegment(**entity.model_dump())

    def _get_filters(self, **filters) -> list[Any]:
        filter_conditions = []

        if "id" in filters:
            filter_conditions.append(self.model.id == filters["id"])
        if "organization_id" in filters:
            filter_conditions.append(
                self.model.organization_id == filters["organization_id"]
            )
        if "payslip_id" in filters:
            filter_conditions.append(self.model.payslip_id == filters["payslip_id"])

        return filter_conditions

    def _get_sort_fields(self, sort):
        return super()._get_sort_fields(sort)

    def _parse_cursor_value(self, val):
        return super()._parse_cursor_value(val)

    def _create_payslip_segments(self, segments: list[dict]):
        self.sync_session.execute(insert(self.model, segments))
