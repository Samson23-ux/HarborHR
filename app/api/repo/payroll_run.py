from collections.abc import Sequence
from datetime import UTC, datetime
from itertools import chain
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import String, cast, delete, func, select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.api.models.adjustment import Adjustment
from app.api.models.payroll_run import PayrollRun, RunOneOffValue
from app.api.models.payslip import Payslip
from app.api.models.statutory_rules import StatutoryRule
from app.api.repo.adjustment import API_ADJUSTMENT_JSON, task_adjustment_json
from app.api.repo.base import BaseRepository
from app.api.schemas.payroll_run import (
    PayrollRunBase,
    PayrollRunInDb,
    PayrollRunListQuery,
    RunOneOffValueBase,
    RunOneOffValueInDb,
)
from app.core.config import get_settings
from app.core.enum import AdjustmentStatus, ComputationStatus, PayrollRunStatus

SETTINGS = get_settings()

API_RUN_ONE_OFF_JSON = {
    "id": RunOneOffValue.id,
    "organization_id": RunOneOffValue.organization_id,
    "payroll_run_id": RunOneOffValue.payroll_run_id,
    "employee_id": RunOneOffValue.employee_id,
    "bonus": cast(RunOneOffValue.bonus, String),
    "reimbursement": cast(RunOneOffValue.reimbursement, String),
    "created_by": RunOneOffValue.created_by,
    "updated_at": RunOneOffValue.updated_at,
    "created_at": RunOneOffValue.created_at,
}

TASK_RUN_ONE_OFF_JSON = {
    "bonus": cast(RunOneOffValue.bonus, String),
    "employer_pension": cast(Payslip.employer_pension, String),
    "reimbursement": cast(RunOneOffValue.reimbursement, String),
}


class PayrollRunRepository(BaseRepository[PayrollRunBase, PayrollRun]):
    model = PayrollRun

    SORT_FIELDS = [  # noqa: RUF012
        "created_at",
        "updated_at",
        "period",
        "started_at",
        "ended_at",
        "last_enqueued_at",
    ]

    def _entity_to_model(self, entity: PayrollRunBase) -> PayrollRun:
        return PayrollRun(**entity.model_dump())

    def _get_filters(self, **filters) -> list[Any]:
        filter_conditions = []

        if "id" in filters:
            filter_conditions.append(self.model.id == filters["id"])
        if "organization_id" in filters:
            filter_conditions.append(
                self.model.organization_id == filters["organization_id"]
            )
        if "period" in filters:
            filter_conditions.append(self.model.period == filters["period"])
        if "run_status" in filters:
            filter_conditions.append(self.model.run_status == filters["run_status"])
        if filters.get("exclude_cancelled"):
            filter_conditions.append(
                self.model.run_status != PayrollRunStatus.CANCELLED
            )
        if "computation_status" in filters:
            filter_conditions.append(
                self.model.computation_status == filters["computation_status"]
            )
        if filters.get("has_summary"):
            filter_conditions.append(self.model.run_summary.is_not(None))

        return filter_conditions

    def _get_sort_fields(self, sort):
        sortable_fields = {
            "period": self.model.period,
            "created_at": self.model.created_at,
            "updated_at": self.model.updated_at,
            "started_at": self.model.started_at,
            "ended_at": self.model.ended_at,
            "last_enqueued_at": self.model.last_enqueued_at,
        }

        column = sortable_fields.get(sort)

        if not column:
            sort_field = "created_at"
            column = self.model.created_at
        else:
            sort_field = sort

        return self.SORT_FIELDS, column, sort_field

    def _parse_cursor_value(self, val, sort_type):
        return super()._parse_cursor_value(val, sort_type)

    async def get_latest_finalized_run(
        self, organization_id: UUID
    ) -> PayrollRun | None:
        stmt = (
            select(self.model)
            .where(
                self.model.organization_id == organization_id,
                self.model.run_status.in_(
                    [PayrollRunStatus.APPROVED, PayrollRunStatus.PAID]
                ),
            )
            .order_by(self.model.period.desc())
            .limit(1)
        )

        res = await self.async_session.execute(stmt)
        return res.scalar()

    async def get_open_run(self, **filters) -> UUID | None:
        filter_conditions = self._get_filters(**filters)

        # periods are the first of their month: an earlier month, not this one
        this_month = datetime.now(ZoneInfo(SETTINGS.DEFAULT_TIMEZONE)).date()
        stmt = select(self.model.id).where(
            self.model.period < this_month.replace(day=1),
            self.model.run_status.in_(
                [PayrollRunStatus.DRAFT, PayrollRunStatus.IN_REVIEW]
            ),
            *filter_conditions,
        )

        res = await self.async_session.execute(stmt)
        return res.scalar()

    async def get_runs(self, list_query: PayrollRunListQuery, **filters) -> dict:
        filter_conditions = self._get_filters(**filters)
        stmt = select(self.model).where(*filter_conditions)
        return await self.sort_and_paginate(stmt, list_query)

    async def create_run(self, run: PayrollRunInDb) -> PayrollRun | None:
        stmt = (
            pg_insert(self.model)
            .values(**run.model_dump())
            .on_conflict_do_nothing(
                index_elements=["organization_id", "period"],
                index_where=text("run_status != 'cancelled'"),
            )
            .returning(self.model)
        )

        res = await self.async_session.execute(stmt)
        return res.scalar()

    async def select_run_with_lock(self, **filters) -> PayrollRun | None:
        stmt = (
            select(self.model)
            .where(*(self._get_filters(**filters)))
            .with_for_update(nowait=True)
        )

        res = await self.async_session.execute(stmt)
        return res.scalar()

    @staticmethod
    def _api_jsonb_object(json_object: dict):
        return func.coalesce(
            func.jsonb_agg(
                func.jsonb_build_object(*chain.from_iterable(json_object.items()))
            ),
            func.jsonb_build_array(),
            type_=JSONB,
        )

    @staticmethod
    def _run_jsonb_object(key, json_object: dict):
        return func.coalesce(
            func.jsonb_object_agg(
                key, func.jsonb_build_object(*chain.from_iterable(json_object.items()))
            ),
            func.jsonb_build_object(),
            type_=JSONB,
        )

    @staticmethod
    def _task_adjustment_subquery(**filters):
        adjustment_object = task_adjustment_json()
        adjustments_sq = (
            select(
                Adjustment.employee_id.label("employee_id"),
                func.coalesce(
                    func.jsonb_agg(
                        func.jsonb_build_object(
                            *chain.from_iterable(adjustment_object.items())
                        )
                    ),
                    func.jsonb_build_array(),
                    type_=JSONB,
                ).label("adjustments"),
            )
            .where(
                Adjustment.status == AdjustmentStatus.PENDING,
                Adjustment.organization_id == filters["organization_id"],
            )
            .group_by(Adjustment.employee_id)
            .subquery()
        )

        return select(
            func.coalesce(
                func.jsonb_object_agg(
                    adjustments_sq.c.employee_id, adjustments_sq.c.adjustments
                ),
                func.jsonb_build_object(),
                type_=JSONB,
            )
        ).scalar_subquery()

    def _run_with_details(self, adjustment_subquery, run_one_off_subquery, **filters):
        return (
            select(
                self.model,
                StatutoryRule,
                adjustment_subquery,
                run_one_off_subquery,
            )
            .join(StatutoryRule, self.model.statutory_rule_id == StatutoryRule.id)
            .where(*(self._get_filters(**filters)))
        )

    async def get_run_with_details(self, **filters):
        adjustment_subquery = (
            select(self._api_jsonb_object(API_ADJUSTMENT_JSON))
            .where(
                Adjustment.payroll_run_id == filters["id"],
                Adjustment.organization_id == filters["organization_id"],
                Adjustment.status == AdjustmentStatus.PENDING,
            )
            .scalar_subquery()
        )

        run_one_off_subquery = (
            select(self._api_jsonb_object(API_RUN_ONE_OFF_JSON))
            .where(
                RunOneOffValue.payroll_run_id == filters["id"],
                RunOneOffValue.organization_id == filters["organization_id"],
            )
            .scalar_subquery()
        )

        res = await self.async_session.execute(
            self._run_with_details(adjustment_subquery, run_one_off_subquery, **filters)
        )
        return res.all()

    def sync_get_run_with_details(self, **filters):
        adjustment_subquery = self._task_adjustment_subquery(**filters)

        run_one_off_subquery = (
            select(
                self._run_jsonb_object(
                    RunOneOffValue.employee_id, TASK_RUN_ONE_OFF_JSON
                )
            )
            .where(
                RunOneOffValue.payroll_run_id == filters["id"],
                RunOneOffValue.organization_id == filters["organization_id"],
            )
            .scalar_subquery()
        )

        res = self.sync_session.execute(
            self._run_with_details(
                adjustment_subquery, run_one_off_subquery, **filters
            ).with_for_update()
        )
        return res.all()

    def get_calculating_runs(self) -> Sequence:
        # security definer function: the recovery task runs across orgs, which
        # rls would otherwise hide; returns (id, organization_id, last_enqueued_at)
        res = self.sync_session.execute(
            text("SELECT id, organization_id, last_enqueued_at FROM calculating_runs()")
        )
        return res.all()

    def lock_calculating_run(self, run_id: UUID, organization_id: UUID):
        # re-read under the run's own org; skips a run that finished meanwhile
        res = self.sync_session.execute(
            select(self.model)
            .where(
                self.model.id == run_id,
                self.model.organization_id == organization_id,
                self.model.computation_status == ComputationStatus.CALCULATING,
            )
            .with_for_update()
        )
        return res.scalar()

    def get_run(self, **filters) -> PayrollRun | None:
        res = self.sync_session.execute(
            select(self.model).where(*self._get_filters(**filters))
        )

        return res.scalar()


class RunOneOffValueRepository(BaseRepository[RunOneOffValueBase, RunOneOffValue]):
    model = RunOneOffValue

    def _entity_to_model(self, entity: RunOneOffValueBase) -> RunOneOffValue:
        return RunOneOffValue(**entity.model_dump())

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
        return super()._get_sort_fields(sort)

    def _parse_cursor_value(self, val, sort_type):
        return super()._parse_cursor_value(val, sort_type)

    async def delete_run_one_off(self, payroll_run_id: UUID, organization_id: UUID):
        await self.async_session.execute(
            delete(self.model).where(
                self.model.payroll_run_id == payroll_run_id,
                self.model.organization_id == organization_id,
            )
        )

    async def create_one_off(self, values: list[RunOneOffValueInDb]):
        values = [o.model_dump(mode="json") for o in values]

        stmt = pg_insert(self.model).values(values)
        stmt = stmt.on_conflict_do_update(
            index_elements=["payroll_run_id", "employee_id"],
            set_={
                "bonus": stmt.excluded.bonus,
                "reimbursement": stmt.excluded.reimbursement,
                "created_by": stmt.excluded.created_by,
                "updated_at": datetime.now(UTC),
            },
        )

        await self.async_session.execute(stmt)
