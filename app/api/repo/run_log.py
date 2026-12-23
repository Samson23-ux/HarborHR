from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import insert, select
from sqlalchemy.orm import joinedload

from app.api.models.run_log import RunStateLog, RunValueLog
from app.api.repo.base import BaseRepository
from app.api.schemas.log import LogBase


class RunValueLogRepository(BaseRepository[LogBase, RunValueLog]):
    model = RunValueLog

    def _entity_to_model(self, entity):
        return RunValueLog(**entity.model_dump())

    def _get_filters(self, **filters):
        return super()._get_filters(**filters)

    def _get_sort_fields(self, sort):
        return super()._get_sort_fields(sort)

    def _parse_cursor_value(self, val, sort_type):
        return super()._parse_cursor_value(val, sort_type)

    def insert_value_log(self, logs: list[dict]):
        self.sync_session.execute(insert(self.model), logs)


class RunStateLogRepository(BaseRepository[LogBase, RunStateLog]):
    model = RunStateLog

    def _entity_to_model(self, entity):
        return RunStateLog(**entity.model_dump())

    def _get_filters(self, **filters):
        filter_conditions = []

        if "id" in filters:
            filter_conditions.append(self.model.id == filters["id"])
        if "organization_id" in filters:
            filter_conditions.append(
                self.model.organization_id == filters["organization_id"]
            )
        return filter_conditions

    def _get_sort_fields(self, sort):
        return super()._get_sort_fields(sort)

    def _parse_cursor_value(self, val, sort_type):
        return super()._parse_cursor_value(val, sort_type)

    async def get_run_state_logs(
        self, last_event_id: UUID, **filters
    ) -> Sequence[RunStateLog]:
        stmt = (
            select(self.model)
            .where(
                *self._get_filters(**filters),
                self.model.created_by.is_(None),
                self.model.id > last_event_id,
            )
            .options(joinedload(self.model.payroll_run))
            # uuid7 ids sort by creation time, so missed events replay in order
            .order_by(self.model.id)
        )

        res = await self.async_session.execute(stmt)
        return res.scalars().unique().all()
