from sqlalchemy import insert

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

    def _parse_cursor_value(self, val):
        return super()._parse_cursor_value(val)

    def insert_value_log(self, logs: list[dict]):
        self.sync_session.execute(insert(self.model), logs)


class RunStateLogRepository(BaseRepository[LogBase, RunStateLog]):
    model = RunStateLog

    def _entity_to_model(self, entity):
        return RunStateLog(**entity.model_dump())

    def _get_filters(self, **filters):
        return super()._get_filters(**filters)

    def _get_sort_fields(self, sort):
        return super()._get_sort_fields(sort)

    def _parse_cursor_value(self, val):
        return super()._parse_cursor_value(val)
