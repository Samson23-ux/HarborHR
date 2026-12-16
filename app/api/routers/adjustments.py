from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from app.api.models.user import User
from app.api.schemas.adjustment import (
    AdjustmentCreate,
    AdjustmentListQuery,
    AdjustmentResponse,
)
from app.api.schemas.response import AllSuccessResponse, SuccessResponse
from app.api.schemas.user import CachedUser
from app.core.enum import Role
from app.deps import (
    AdjustmentServiceDep,
    EmployeeServiceDep,
    PayrollRunServiceDep,
    read_limiter,
    require_roles,
    write_limiter,
)

router = APIRouter()


@router.get(
    "/adjustments",
    status_code=200,
    description="Get all adjustments",
    response_model=AllSuccessResponse[AdjustmentResponse],
    dependencies=[read_limiter],
)
async def get_adjustments(
    request: Request,
    list_query: Annotated[AdjustmentListQuery, Query()],
    curr_user: Annotated[
        User | CachedUser, Depends(require_roles([Role.ADMIN, Role.PAYROLL_OFFICER]))
    ],
    adjustment_service: AdjustmentServiceDep,
):
    adjustments, cursor = await adjustment_service.get_adjustments(
        curr_user, list_query
    )

    return AllSuccessResponse(
        message="Adjustments retrieved successfully",
        data=adjustments,
        cursor=cursor,
    )


@router.get(
    "/adjustments/{id}",
    status_code=200,
    description="Get an adjustment",
    response_model=SuccessResponse[AdjustmentResponse],
    dependencies=[read_limiter],
)
async def get_adjustment(
    id: UUID,
    request: Request,
    curr_user: Annotated[
        User | CachedUser, Depends(require_roles([Role.ADMIN, Role.PAYROLL_OFFICER]))
    ],
    adjustment_service: AdjustmentServiceDep,
):
    adjustment = await adjustment_service.get_adjustment(curr_user, id)

    return SuccessResponse(message="Adjustment retrieved successfully", data=adjustment)


@router.post(
    "/adjustments",
    status_code=201,
    description="Create an adjustment for an employee",
    response_model=SuccessResponse[AdjustmentResponse],
    dependencies=[write_limiter],
)
async def create_adjustment(
    request: Request,
    adjustment_create: AdjustmentCreate,
    curr_user: Annotated[
        User | CachedUser, Depends(require_roles([Role.ADMIN, Role.PAYROLL_OFFICER]))
    ],
    adjustment_service: AdjustmentServiceDep,
    employee_service: EmployeeServiceDep,
    payroll_run_service: PayrollRunServiceDep,
):
    adjustment = await adjustment_service.create_adjustment(
        curr_user, employee_service, payroll_run_service, adjustment_create
    )

    return SuccessResponse(message="Adjustment created successfully", data=adjustment)
