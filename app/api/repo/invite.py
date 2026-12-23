from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert

from app.api.models.invite import Invite
from app.api.repo.base import BaseRepository
from app.api.schemas.invite import InviteInDb, InviteListQuery
from app.core.enum import InviteStatus


class InviteRepository(BaseRepository[InviteInDb, Invite]):
    model = Invite

    SORT_FIELDS = ["used_at", "expires_at", "created_at"]  # noqa: RUF012

    def _entity_to_model(self, entity: InviteInDb) -> Invite:
        return Invite(**entity.model_dump())

    def _get_filters(self, **filters) -> list[Any]:
        filter_conditions = []

        if "id" in filters:
            filter_conditions.append(self.model.id == filters["id"])
        if "employee_id" in filters:
            filter_conditions.append(self.model.employee_id == filters["employee_id"])
        if "organization_id" in filters:
            filter_conditions.append(
                self.model.organization_id == filters["organization_id"]
            )
        if "hashed_token" in filters:
            filter_conditions.append(self.model.hashed_token == filters["hashed_token"])
        if "status" in filters:
            filter_conditions.append(self.model.status == filters["status"])

        return filter_conditions

    def _get_sort_fields(self, sort):
        sortable_fields = {
            "used_at": self.model.used_at,
            "expires_at": self.model.expires_at,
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

    async def create_invite(self, invite: InviteInDb) -> Invite | None:
        stmt = (
            insert(self.model)
            .values(**invite.model_dump())
            .on_conflict_do_nothing(
                index_elements=["employee_id"],
                index_where=text(f"status = '{InviteStatus.ACTIVE.value}'"),
            )
            .returning(self.model)
        )

        res = await self.async_session.execute(stmt)
        return res.scalar()

    async def get_invite(self, **filters) -> Invite | None:
        filter_conditions = self._get_filters(**filters)
        stmt = select(self.model).where(*filter_conditions).with_for_update()

        res = await self.async_session.execute(stmt)
        invite: Invite | None = res.scalar()

        if invite:
            # accept is unauthenticated, so there is no org yet and rls would hide
            # the employee; take it from the invite matched by its secret token
            await self.set_org_id_async(invite.organization_id)
            await self.async_session.refresh(invite, attribute_names=["employee"])

        return invite

    async def get_invites(self, list_query: InviteListQuery, **filters) -> dict:
        filter_conditions = self._get_filters(**filters)

        stmt = select(self.model).where(*filter_conditions)
        return await self.sort_and_paginate(stmt, list_query)

    def sync_expire_invite(self, invite_id: UUID):
        # only an invite still waiting on its email; one accepted meanwhile stays
        self.sync_session.execute(
            update(self.model)
            .where(self.model.id == invite_id, self.model.status == InviteStatus.ACTIVE)
            .values(status=InviteStatus.EXPIRED)
        )

    def sync_expire_invites(self) -> int:
        stmt = (
            update(self.model)
            .where(
                self.model.status == InviteStatus.ACTIVE,
                self.model.expires_at <= datetime.now(UTC),
            )
            .values(status=InviteStatus.EXPIRED)
        )

        res = self.sync_session.execute(stmt)
        return res.rowcount or 0
