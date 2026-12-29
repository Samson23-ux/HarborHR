from fastapi import APIRouter

from app.api.routers import (
    adjustments,
    auth,
    dashboard,
    employee,
    events,
    invite,
    organization,
    payroll_run,
    payslip,
    statutory_rules,
)
from app.core.config import get_settings

SETTINGS = get_settings()

router = APIRouter(prefix=SETTINGS.API_PREFIX)

router.include_router(adjustments.router, tags=["Adjustments"])
router.include_router(auth.router, tags=["Auth"])
router.include_router(invite.router, tags=["Invite"])
router.include_router(dashboard.router, tags=["Dashboard"])
router.include_router(events.router, tags=["Events"])
router.include_router(employee.router, tags=["Employee"])
router.include_router(payroll_run.router, tags=["Payroll Run"])
router.include_router(payslip.router, tags=["Payslip"])
router.include_router(organization.router, tags=["Organization"])
router.include_router(statutory_rules.router, tags=["Statutory Rules"])
