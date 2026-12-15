from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import StreamingResponse

from app.api.models.user import User
from app.api.schemas.user import CachedUser
from app.core.enum import Role
from app.deps import EventServiceDep, RunStateLogServiceDep, require_roles

router = APIRouter()


@router.get(
    "/events",
    status_code=200,
    response_class=StreamingResponse,
    description="Receive payroll run events",
)
async def stream_events(
    request: Request,
    event_bus: EventServiceDep,
    curr_user: Annotated[
        User | CachedUser, Depends(require_roles([Role.ADMIN, Role.PAYROLL_OFFICER]))
    ],
    log_service: RunStateLogServiceDep,
    x_last_event_id: Annotated[UUID | None, Header()] = None,
):
    return StreamingResponse(
        content=event_bus.event_generator(
            request, curr_user, x_last_event_id, log_service
        ),
        media_type="text/event-stream",
    )
