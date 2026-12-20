from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.api.models.idempotency import RequestIdempotencyKey
from app.api.repo.base import BaseRepository
from app.api.schemas.idempotency import IdempotencyKeyInDb, RequestIdempotencyKeyBase
from app.core.config import get_settings

SETTINGS = get_settings()


class RequestIdempotencyKeyRepository(
    BaseRepository[RequestIdempotencyKeyBase, RequestIdempotencyKey]
):
    model = RequestIdempotencyKey

    def _entity_to_model(
        self, entity: RequestIdempotencyKeyBase
    ) -> RequestIdempotencyKey:
        return RequestIdempotencyKey(**entity.model_dump())

    def _get_filters(self, **filters) -> list[Any]:
        filter_conditions = []

        if "id" in filters:
            filter_conditions.append(self.model.id == filters["id"])
        if "organization_id" in filters:
            filter_conditions.append(
                self.model.organization_id == filters["organization_id"]
            )
        if "user_id" in filters:
            filter_conditions.append(self.model.user_id == filters["user_id"])
        if "key" in filters:
            filter_conditions.append(self.model.key == filters["key"])

        return filter_conditions

    def _get_sort_fields(self, sort):
        return super()._get_sort_fields(sort)

    def _parse_cursor_value(self, val, sort_type):
        return super()._parse_cursor_value(val, sort_type)

    async def create_idempotency(
        self, key: IdempotencyKeyInDb
    ) -> RequestIdempotencyKey | None:
        stmt = pg_insert(self.model).values(**key.model_dump())
        stmt = stmt.on_conflict_do_update(
            index_elements=["organization_id", "key"],
            set_={
                "user_id": stmt.excluded.user_id,
                "request_hash": stmt.excluded.request_hash,
                "response_status": None,
                "response_body": None,
                "created_at": datetime.now(UTC),
                "expires_at": datetime.now(UTC)
                + timedelta(hours=SETTINGS.IDEMPOTENCY_EXPIRES_AT),
            },
            where=(self.model.expires_at < datetime.now(UTC)),
        ).returning(self.model)

        res = await self.async_session.execute(stmt)
        return res.scalar()

    def sync_delete_expired_keys(self) -> int:
        # security definer function: the table is under rls and this runs across orgs
        res = self.sync_session.execute(text("SELECT purge_expired_idempotency_keys()"))
        return res.scalar() or 0
