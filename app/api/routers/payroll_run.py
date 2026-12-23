from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request

from app.api.models.user import User
from app.api.schemas.payroll_run import (
    PayrollRunCreate,
    PayrollRunListQuery,
    PayrollRunMarkPaid,
    PayrollRunRemittance,
    PayrollRunResponse,
    PayrollRunSendBack,
    PayrollRunSummary,
    PayrollRunSummaryItem,
    PayrollRunWithDetails,
    RunParticipantListQuery,
    RunParticipantResponse,
)
from app.api.schemas.payslip import PayslipListQuery, PayslipResponseWithSegment
from app.api.schemas.response import AllSuccessResponse, SuccessResponse
from app.api.schemas.user import CachedUser
from app.core.enum import Role
from app.deps import (
    PayrollRunServiceDep,
    PayslipServiceDep,
    RunParticipantServiceDep,
    UnitOfWorkRepo,
    read_limiter,
    require_roles,
    write_limiter,
)

router = APIRouter()


@router.get(
    "/runs",
    status_code=200,
    response_model=AllSuccessResponse[PayrollRunResponse],
    description="Get all runs",
    dependencies=[read_limiter],
)
async def get_runs(
    request: Request,
    list_query: Annotated[PayrollRunListQuery, Query()],
    curr_user: Annotated[
        User | CachedUser, Depends(require_roles([Role.ADMIN, Role.PAYROLL_OFFICER]))
    ],
    run_service: PayrollRunServiceDep,
):
    runs, cursor = await run_service.get_runs(curr_user, list_query)

    return AllSuccessResponse(
        message="Payroll runs retrieved successfully",
        data=runs,
        cursor=cursor,
    )


@router.get(
    "/runs/summaries",
    status_code=200,
    response_model=AllSuccessResponse[PayrollRunSummaryItem],
    description="Get all run summaries",
    dependencies=[read_limiter],
)
async def get_run_summaries(
    request: Request,
    list_query: Annotated[PayrollRunListQuery, Query()],
    curr_user: Annotated[
        User | CachedUser, Depends(require_roles([Role.ADMIN, Role.PAYROLL_OFFICER]))
    ],
    run_service: PayrollRunServiceDep,
):
    summaries, cursor = await run_service.get_run_summaries(curr_user, list_query)

    return AllSuccessResponse(
        message="Payroll run summaries retrieved successfully",
        data=summaries,
        cursor=cursor,
    )


@router.get(
    "/runs/remittances",
    status_code=200,
    response_model=AllSuccessResponse[PayrollRunRemittance],
    description="Get all run remittances",
    dependencies=[read_limiter],
)
async def get_run_remittances(
    request: Request,
    list_query: Annotated[PayrollRunListQuery, Query()],
    curr_user: Annotated[
        User | CachedUser, Depends(require_roles([Role.ADMIN, Role.PAYROLL_OFFICER]))
    ],
    run_service: PayrollRunServiceDep,
):
    remittances, cursor = await run_service.get_run_remittances(curr_user, list_query)

    return AllSuccessResponse(
        message="Payroll run remittances retrieved successfully",
        data=remittances,
        cursor=cursor,
    )


@router.get(
    "/runs/{id}",
    status_code=200,
    response_model=SuccessResponse[PayrollRunResponse | PayrollRunWithDetails],
    description="Get a run",
    dependencies=[read_limiter],
)
async def get_run(
    id: UUID,
    request: Request,
    curr_user: Annotated[
        User | CachedUser, Depends(require_roles([Role.ADMIN, Role.PAYROLL_OFFICER]))
    ],
    run_service: PayrollRunServiceDep,
    details: Annotated[bool | None, Query()] = None,
):
    run = await run_service.get_run(curr_user, id, details)
    return SuccessResponse(message="Payroll run retrieved successfully", data=run)


@router.get(
    "/runs/{id}/summary",
    status_code=200,
    response_model=SuccessResponse[PayrollRunSummary],
    description="Get a run summary",
    dependencies=[read_limiter],
)
async def get_run_summary(
    id: UUID,
    request: Request,
    curr_user: Annotated[
        User | CachedUser, Depends(require_roles([Role.ADMIN, Role.PAYROLL_OFFICER]))
    ],
    run_service: PayrollRunServiceDep,
):
    summary = await run_service.get_run_summary(curr_user, id)
    return SuccessResponse(
        message="Payroll run summary retrieved successfully", data=summary
    )


@router.get(
    "/runs/{id}/remittance",
    status_code=200,
    response_model=SuccessResponse[PayrollRunRemittance],
    description="Get a run remittance",
    dependencies=[read_limiter],
)
async def get_run_remittance(
    id: UUID,
    request: Request,
    curr_user: Annotated[
        User | CachedUser, Depends(require_roles([Role.ADMIN, Role.PAYROLL_OFFICER]))
    ],
    run_service: PayrollRunServiceDep,
):
    remittance = await run_service.get_run_remittance(curr_user, id)
    return SuccessResponse(
        message="Payroll run remittance retrieved successfully", data=remittance
    )


@router.get(
    "/runs/{id}/payslips",
    status_code=200,
    response_model=AllSuccessResponse[PayslipResponseWithSegment],
    description="Get run payslips",
    dependencies=[read_limiter],
)
async def get_payslips(
    id: UUID,
    request: Request,
    list_query: Annotated[PayslipListQuery, Query(...)],
    curr_user: Annotated[
        User | CachedUser, Depends(require_roles([Role.ADMIN, Role.PAYROLL_OFFICER]))
    ],
    run_service: PayrollRunServiceDep,
    payslip_service: PayslipServiceDep,
):
    payslips, cursor = await run_service.get_run_payslips(
        id, curr_user, list_query, payslip_service
    )
    return AllSuccessResponse(
        message="Payslips retrieved successfully", data=payslips, cursor=cursor
    )


@router.get(
    "/runs/{id}/participants",
    status_code=200,
    response_model=AllSuccessResponse[RunParticipantResponse],
    description="Get all participants for a run",
    dependencies=[read_limiter],
)
async def get_run_participants(
    id: UUID,
    request: Request,
    list_query: Annotated[RunParticipantListQuery, Query()],
    curr_user: Annotated[
        User | CachedUser, Depends(require_roles([Role.ADMIN, Role.PAYROLL_OFFICER]))
    ],
    participant_service: RunParticipantServiceDep,
):
    participants, cursor = await participant_service.get_run_participants(
        curr_user, id, list_query
    )

    return AllSuccessResponse(
        message="Run participants retrieved successfully",
        data=participants,
        cursor=cursor,
    )


@router.get(
    "/runs/{id}/participants/{participant_id}",
    status_code=200,
    response_model=SuccessResponse[RunParticipantResponse],
    description="Get a run participant",
    dependencies=[read_limiter],
)
async def get_run_participant(
    id: UUID,
    participant_id: UUID,
    request: Request,
    curr_user: Annotated[
        User | CachedUser, Depends(require_roles([Role.ADMIN, Role.PAYROLL_OFFICER]))
    ],
    participant_service: RunParticipantServiceDep,
):
    participant = await participant_service.get_run_participant(
        curr_user, id, participant_id
    )

    return SuccessResponse(
        message="Run participant retrieved successfully", data=participant
    )


@router.post(
    "/runs",
    status_code=202,
    response_model=SuccessResponse[PayrollRunResponse],
    description="Start a run for the current period",
    dependencies=[write_limiter],
)
async def start_run(
    request: Request,
    uow: UnitOfWorkRepo,
    run_create: PayrollRunCreate,
    run_service: PayrollRunServiceDep,
    idempotency_key: Annotated[str, Header(..., min_length=1)],
    curr_user: Annotated[
        User | CachedUser, Depends(require_roles([Role.ADMIN, Role.PAYROLL_OFFICER]))
    ],
):
    response = await run_service.start_run(
        request, curr_user, uow, run_create, idempotency_key
    )

    return SuccessResponse(message="Payroll run started successfully", data=response)


@router.post(
    "/runs/{id}/recalculate",
    status_code=202,
    response_model=SuccessResponse[PayrollRunResponse],
    description="Recalculate a run",
    dependencies=[write_limiter],
)
async def recalculate_run(
    id: UUID,
    request: Request,
    uow: UnitOfWorkRepo,
    run_create: PayrollRunCreate,
    run_service: PayrollRunServiceDep,
    idempotency_key: Annotated[str, Header(..., min_length=1)],
    curr_user: Annotated[
        User | CachedUser, Depends(require_roles([Role.ADMIN, Role.PAYROLL_OFFICER]))
    ],
):
    response = await run_service.recalculate_run(
        request, curr_user, uow, id, run_create, idempotency_key
    )

    return SuccessResponse(
        message="Payroll run recalculated successfully", data=response
    )


@router.patch(
    "/runs/{id}/send-back",
    status_code=200,
    response_model=SuccessResponse[PayrollRunResponse],
    description="Send back a run to draft from in_review state",
    dependencies=[write_limiter],
)
async def send_back(
    id: UUID,
    request: Request,
    uow: UnitOfWorkRepo,
    run_service: PayrollRunServiceDep,
    idempotency_key: Annotated[str, Header(..., min_length=1)],
    send_back_request: PayrollRunSendBack,
    curr_user: Annotated[
        User | CachedUser, Depends(require_roles([Role.ADMIN, Role.PAYROLL_OFFICER]))
    ],
):
    response = await run_service.send_back_to_draft(
        request, id, curr_user, send_back_request.reason, idempotency_key, uow
    )

    return SuccessResponse(
        message="Payroll run sent back to draft successfully", data=response
    )


@router.patch(
    "/runs/{id}/cancel",
    status_code=200,
    response_model=SuccessResponse[PayrollRunResponse],
    description="Cancel a run",
    dependencies=[write_limiter],
)
async def cancel_run(
    id: UUID,
    request: Request,
    uow: UnitOfWorkRepo,
    run_service: PayrollRunServiceDep,
    idempotency_key: Annotated[str, Header(..., min_length=1)],
    curr_user: Annotated[
        User | CachedUser, Depends(require_roles([Role.ADMIN, Role.PAYROLL_OFFICER]))
    ],
):
    response = await run_service.cancel_run(
        request, id, curr_user, idempotency_key, uow
    )

    return SuccessResponse(message="Payroll run cancelled successfully", data=response)


@router.patch(
    "/runs/{id}/submit",
    status_code=200,
    response_model=SuccessResponse[PayrollRunResponse],
    description="Submit a run",
    dependencies=[write_limiter],
)
async def submit_run(
    id: UUID,
    request: Request,
    uow: UnitOfWorkRepo,
    run_service: PayrollRunServiceDep,
    idempotency_key: Annotated[str, Header(..., min_length=1)],
    curr_user: Annotated[
        User | CachedUser, Depends(require_roles([Role.ADMIN, Role.PAYROLL_OFFICER]))
    ],
):
    response = await run_service.submit_run(
        request, id, curr_user, idempotency_key, uow
    )

    return SuccessResponse(message="Payroll run submitted successfully", data=response)


@router.patch(
    "/runs/{id}/approve",
    status_code=200,
    response_model=SuccessResponse[PayrollRunResponse],
    description="Approve a run",
    dependencies=[write_limiter],
)
async def approve_run(
    id: UUID,
    request: Request,
    uow: UnitOfWorkRepo,
    run_service: PayrollRunServiceDep,
    idempotency_key: Annotated[str, Header(..., min_length=1)],
    curr_user: Annotated[User | CachedUser, Depends(require_roles([Role.ADMIN]))],
):
    response = await run_service.approve_run(
        request, id, curr_user, idempotency_key, uow
    )

    return SuccessResponse(message="Payroll run approved successfully", data=response)


@router.patch(
    "/runs/{id}/mark-paid",
    status_code=200,
    response_model=SuccessResponse[PayrollRunResponse],
    description="Mark a run as paid",
    dependencies=[write_limiter],
)
async def mark_paid(
    id: UUID,
    request: Request,
    uow: UnitOfWorkRepo,
    run_service: PayrollRunServiceDep,
    idempotency_key: Annotated[str, Header(..., min_length=1)],
    mark_paid_request: PayrollRunMarkPaid,
    curr_user: Annotated[User | CachedUser, Depends(require_roles([Role.ADMIN]))],
):
    response = await run_service.mark_paid(
        request,
        id,
        curr_user,
        mark_paid_request.payment_reference,
        idempotency_key,
        uow,
    )

    return SuccessResponse(
        message="Payroll run mark as paid successfully", data=response
    )
