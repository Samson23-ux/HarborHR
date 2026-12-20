from uuid import UUID

import sentry_sdk
import sentry_sdk.logger as sentry_logger

from app.api.models.user import User
from app.api.repo.run_participant import RunParticipantRepository
from app.api.schemas.payroll_run import (
    RunParticipantInDb,
    RunParticipantListQuery,
    RunParticipantResponse,
)
from app.api.schemas.user import CachedUser
from app.core.exceptions import InvalidCursorError, NotFoundError, ServerError


class RunParticipantService:
    def __init__(self, run_participant_repo: RunParticipantRepository):
        self._run_participant_repo = run_participant_repo

    async def create_participant(self, participant: RunParticipantInDb):
        self._run_participant_repo.add(entity=participant)

    async def get_participant(self, **filters) -> bool:
        return await self._run_participant_repo.get_participant(**filters)

    async def get_run_participants(
        self,
        curr_user: User | CachedUser,
        run_id: UUID,
        list_query: RunParticipantListQuery,
    ) -> tuple[list[RunParticipantResponse], str | None]:
        org_id = curr_user.organization_id
        await self._run_participant_repo.set_org_id_async(org_id)

        try:
            filters: dict = list_query.model_dump(
                exclude={"limit", "sort", "cursor"}, exclude_none=True
            )
            filters["organization_id"] = org_id
            filters["payroll_run_id"] = run_id

            records: dict = await self._run_participant_repo.get_participants(
                list_query, **filters
            )

            cursor, participants = records.get("cursor"), records.get("data")

            if not participants:
                sentry_logger.warning(
                    "Run participants not found for payroll run {run_id}",
                    run_id=run_id,
                    details={"org_id": org_id},
                )
                raise NotFoundError(entity="Run participants")

            return [
                RunParticipantResponse.model_validate(participant)
                for participant in participants
            ], cursor
        except NotFoundError, InvalidCursorError:
            raise
        except Exception as exc:
            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while retrieving run participants",
                run_id=run_id,
                details={"org_id": org_id},
            )
            raise ServerError() from exc

    async def get_run_participant(
        self,
        curr_user: User | CachedUser,
        run_id: UUID,
        participant_id: UUID,
    ) -> RunParticipantResponse:
        org_id = curr_user.organization_id
        await self._run_participant_repo.set_org_id_async(org_id)

        try:
            participant = await self._run_participant_repo.get_record(
                id=participant_id,
                organization_id=org_id,
                payroll_run_id=run_id,
            )

            if not participant:
                sentry_logger.warning(
                    "Run participant not found with id {participant_id}",
                    participant_id=participant_id,
                    run_id=run_id,
                    details={"org_id": org_id},
                )
                raise NotFoundError(entity="Run participant")

            return RunParticipantResponse.model_validate(participant)
        except NotFoundError:
            raise
        except Exception as exc:
            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while retrieving run participant {participant_id}",
                participant_id=participant_id,
                run_id=run_id,
                details={"org_id": org_id},
            )
            raise ServerError() from exc
