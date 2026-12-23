from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import delete, insert, select
from sqlalchemy.orm import joinedload, selectinload

from app.api.models.payroll_run import PayrollRun
from app.api.models.payslip import Payslip, PayslipSegment
from app.api.repo.base import BaseRepository
from app.api.schemas.payslip import PayslipBase, PayslipListQuery, PayslipSegmentBase
from app.core.enum import PayrollRunStatus

EMPLOYEE_VISIBLE_RUN_STATUSES = (PayrollRunStatus.APPROVED, PayrollRunStatus.PAID)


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

    def _parse_cursor_value(self, val, sort_type):
        return super()._parse_cursor_value(val, sort_type)

    async def get_negative_net_pay(self, **filters) -> Sequence[UUID]:
        stmt = select(self.model.employee_id).where(
            *(self._get_filters(**filters)), self.model.net_pay < 0
        )

        res = await self.async_session.execute(stmt)
        return res.scalars().all()

    async def get_payslips(self, list_query: PayslipListQuery, **filters) -> dict:
        stmt = (
            select(self.model)
            .where(*(self._get_filters(**filters)))
            .options(selectinload(self.model.segments))
        )

        return await self.sort_and_paginate(stmt, list_query)

    async def get_employee_payslips(
        self,
        list_query: PayslipListQuery,
        employee_id: UUID,
        organization_id: UUID,
    ) -> dict:
        stmt = (
            select(self.model)
            .join(PayrollRun, self.model.payroll_run_id == PayrollRun.id)
            .where(
                self.model.organization_id == organization_id,
                self.model.employee_id == employee_id,
                PayrollRun.run_status.in_(EMPLOYEE_VISIBLE_RUN_STATUSES),
            )
            .options(selectinload(self.model.segments))
        )

        return await self.sort_and_paginate(stmt, list_query)

    async def get_employee_payslip(
        self,
        payslip_id: UUID,
        employee_id: UUID,
        organization_id: UUID,
    ) -> Payslip | None:
        stmt = (
            select(self.model)
            .join(PayrollRun, self.model.payroll_run_id == PayrollRun.id)
            .where(
                self.model.id == payslip_id,
                self.model.organization_id == organization_id,
                self.model.employee_id == employee_id,
                PayrollRun.run_status.in_(EMPLOYEE_VISIBLE_RUN_STATUSES),
            )
            .options(joinedload(self.model.segments))
        )

        res = await self.async_session.execute(stmt)
        return res.unique().scalar_one_or_none()

    async def has_payslip(
        self, payroll_run_id: UUID, employee_id: UUID, organization_id: UUID
    ) -> bool:
        res = await self.async_session.execute(
            select(self.model.id)
            .where(
                self.model.payroll_run_id == payroll_run_id,
                self.model.employee_id == employee_id,
                self.model.organization_id == organization_id,
            )
            .limit(1)
        )
        return res.scalar() is not None

    def create_payslips(self, slips: list[dict]):
        self.sync_session.execute(insert(self.model), slips)

    def delete_run_payslips(self, payroll_run_id: UUID, organization_id: UUID):
        # segments first: they reference payslips with ondelete=restrict
        run_slips = select(self.model.id).where(
            self.model.payroll_run_id == payroll_run_id,
            self.model.organization_id == organization_id,
        )
        self.sync_session.execute(
            delete(PayslipSegment).where(PayslipSegment.payslip_id.in_(run_slips))
        )
        self.sync_session.execute(
            delete(self.model).where(
                self.model.payroll_run_id == payroll_run_id,
                self.model.organization_id == organization_id,
            )
        )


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

    def _parse_cursor_value(self, val, sort_type):
        return super()._parse_cursor_value(val, sort_type)

    def create_payslip_segments(self, segments: list[dict]):
        self.sync_session.execute(insert(self.model), segments)
