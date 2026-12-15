import asyncio
import json
from uuid import UUID

import sentry_sdk
import sentry_sdk.logger as sentry_logger
from fastapi import Request
from fastapi.sse import format_sse_event

from app.api.models.user import User
from app.api.schemas.payroll_run import PayrollRunResponse
from app.api.schemas.user import CachedUser
from app.api.services.event_bus import EventBus
from app.api.services.log import RunStateLogService
from app.core.enum import ComputationStatus, EventType
from app.core.exceptions import ServerError

RETRY_SSE = 3000
EVENT_MAPPING = {
    ComputationStatus.FAILED: EventType.RUN_FAILED,
    ComputationStatus.CALCULATED: EventType.RUN_COMPLETED,
    ComputationStatus.CALCULATING: EventType.RUN_IN_PROGRESS,
}


class EventService:
    def __init__(self, event_bus: EventBus):
        self.event_bus = event_bus

    @staticmethod
    def _payload(event: dict):
        id = event["event_id"]
        event_type = event["event_type"]
        data = json.dumps(event["data"])

        return id, event_type, data

    @staticmethod
    def _sse(event_id: str, data: str, event_type: EventType):
        return format_sse_event(
            data_str=data, event=event_type, id=event_id, retry=RETRY_SSE
        )

    async def replay_missed_event(
        self, last_event_id: UUID | None, org_id: UUID, log_service: RunStateLogService
    ):
        if not last_event_id:
            return

        logs = log_service.get_state_logs(last_event_id, organization_id=org_id)

        for log in logs:
            computation_status = log.payroll_run.computation_status
            payload = PayrollRunResponse.model_validate(log.payroll_run).model_dump(
                mode="json"
            )

            yield {
                "event_type": EVENT_MAPPING[computation_status],
                "data": payload,
                "event_id": str(log.id),
            }

    async def event_generator(
        self,
        request: Request,
        curr_user: User | CachedUser,
        last_event_id: UUID | None,
        log_service: RunStateLogService,
    ):
        org_id = curr_user.organization_id

        self.event_bus.set_pubsub()
        channel = f"events:{org_id}"

        try:
            await self.event_bus.subscribe(channel)

            async for missed_event in self.replay_missed_event(
                last_event_id, org_id, log_service
            ):
                if await request.is_disconnected():
                    break

                id, event_type, data = self._payload(missed_event)
                yield self._sse(id, data, event_type)

            while True:
                if await request.is_disconnected():
                    break

                message = await self.event_bus.get_message()

                if message:
                    try:
                        event = json.loads(message["data"])
                        id, event_type, data = self._payload(event)

                        yield self._sse(id, data, event_type)
                    except json.JSONDecodeError, KeyError, TypeError:
                        sentry_logger.error("Failed to deserialize message")
                        continue
                else:
                    yield ": ping \n\n"
        except asyncio.TimeoutError:  # noqa: UP041
            yield ": ping \n\n"
        except asyncio.CancelledError:
            sentry_logger.info(f"Subscription cancelled for channel: {channel}")
        except Exception as exc:
            sentry_sdk.capture_exception(exc)
            sentry_logger.error("Error occured while listening for event")

            raise ServerError() from exc
        finally:
            await self.event_bus.unsubscribe(channel)
            await self.event_bus.close_pubsub()
