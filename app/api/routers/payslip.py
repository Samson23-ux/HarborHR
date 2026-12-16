from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from app.api.models.user import User
from app.api.schemas.payslip import PayslipListQuery, PayslipResponseWithSegment
from app.api.schemas.response import AllSuccessResponse, SuccessResponse
from app.api.schemas.user import CachedUser
from app.core.enum import Role
from app.deps import PayslipServiceDep, read_limiter, require_roles

router = APIRouter()


@router.get(
    "/payslips",
    status_code=200,
    description="Get employee payslips",
    response_model=AllSuccessResponse[PayslipResponseWithSegment],
    dependencies=[read_limiter],
)
async def get_employee_payslips(
    request: Request,
    list_query: Annotated[PayslipListQuery, Query()],
    curr_user: Annotated[User | CachedUser, Depends(require_roles([Role.EMPLOYEE]))],
    payslip_service: PayslipServiceDep,
):
    payslips, cursor = await payslip_service.get_employee_payslips(
        curr_user, list_query
    )

    return AllSuccessResponse(
        message="Payslips retrieved successfully", data=payslips, cursor=cursor
    )


@router.get(
    "/payslips/{id}",
    status_code=200,
    description="Get an employee payslip",
    response_model=SuccessResponse[PayslipResponseWithSegment],
    dependencies=[read_limiter],
)
async def get_employee_payslip(
    id: UUID,
    request: Request,
    curr_user: Annotated[User | CachedUser, Depends(require_roles([Role.EMPLOYEE]))],
    payslip_service: PayslipServiceDep,
):
    payslip = await payslip_service.get_employee_payslip(curr_user, id)

    return SuccessResponse(message="Payslip retrieved successfully", data=payslip)
