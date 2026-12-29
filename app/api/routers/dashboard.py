from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from app.api.models.user import User
from app.api.schemas.dashboard import DashboardQueryParams, DashboardResponse
from app.api.schemas.response import SuccessResponse
from app.api.schemas.user import CachedUser
from app.core.enum import Role
from app.deps import DashboardServiceDep, read_limiter, require_roles

router = APIRouter()


@router.get(
    "/dashboard",
    status_code=200,
    description="Get organization dashboard",
    response_model=SuccessResponse[DashboardResponse],
    dependencies=[read_limiter],
)
async def get_dashboard(
    request: Request,
    dashboard_service: DashboardServiceDep,
    query_params: Annotated[DashboardQueryParams, Query(...)],
    curr_user: Annotated[
        CachedUser | User, Depends(require_roles([Role.ADMIN, Role.PAYROLL_OFFICER]))
    ],
):
    dashboard: DashboardResponse = await dashboard_service.get_dashboard(
        curr_user, query_params
    )
    return SuccessResponse(message="Dashboard retrieved successfully", data=dashboard)
