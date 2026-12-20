from typing import Any

from sqlalchemy import select

from app.api.models.run_participant import RunParticipant
from app.api.repo.base import BaseRepository
from app.api.schemas.payroll_run import (
    RunParticipantBase,
    RunParticipantListQuery,
)


class RunParticipantRepository(BaseRepository[RunParticipantBase, RunParticipant]):
    model = RunParticipant

    SORT_FIELDS = ["created_at"]  # noqa: RUF012

    def _entity_to_model(self, entity: RunParticipantBase) -> RunParticipant:
        return RunParticipant(**entity.model_dump())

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
        if "user_id" in filters:
            filter_conditions.append(self.model.user_id == filters["user_id"])
        if "action" in filters:
            filter_conditions.append(self.model.action == filters["action"])

        return filter_conditions

    def _get_sort_fields(self, sort):
        sortable_fields = {
            "created_at": self.model.created_at,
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

    async def get_participants(
        self, list_query: RunParticipantListQuery, **filters
    ) -> dict:
        filter_conditions = self._get_filters(**filters)
        stmt = select(self.model).where(*filter_conditions)
        return await self.sort_and_paginate(stmt, list_query)

    async def get_participant(self, **filters) -> bool:
        stmt = select(self.model.id).where(*(self._get_filters(**filters)))

        res = await self.async_session.execute(stmt)
        return res.scalar() is not None
