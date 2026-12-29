from typing import Annotated

import sentry_sdk.logger as sentry_logger
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.models.user import User
from app.api.repo.adjustment import AdjustmentRepository
from app.api.repo.email import EmailRepository
from app.api.repo.employee import EmployeeRepository
from app.api.repo.employee_pay import EmployeePayRepository
from app.api.repo.employment_period import EmploymentPeriodRepository
from app.api.repo.idempotency import RequestIdempotencyKeyRepository
from app.api.repo.invite import InviteRepository
from app.api.repo.organization import OrganizationRepository
from app.api.repo.payroll_run import PayrollRunRepository, RunOneOffValueRepository
from app.api.repo.payslip import PayslipRepository, PayslipSegmentRepository
from app.api.repo.redis import RedisRepository
from app.api.repo.role import RoleRepository
from app.api.repo.run_log import RunStateLogRepository
from app.api.repo.run_participant import RunParticipantRepository
from app.api.repo.statutory_rules import StatutoryRuleRepository
from app.api.repo.uow import UnitOfWorkRepository
from app.api.repo.user import UserRepository
from app.api.schemas.user import CachedUser
from app.api.services.adjustment import AdjustmentService
from app.api.services.auth import AuthService
from app.api.services.dashboard import DashBoardService
from app.api.services.email import EmailService
from app.api.services.employee import EmployeeService
from app.api.services.employee_pay import EmployeePayService
from app.api.services.employment_period import EmploymentPeriodService
from app.api.services.event_bus import EventBus
from app.api.services.events import EventService
from app.api.services.idempotency import RequestIdempotencyKeyService
from app.api.services.invite import InviteService
from app.api.services.log import RunStateLogService
from app.api.services.organization import OrganizationService
from app.api.services.otp import OtpService
from app.api.services.payroll_run import PayrollRunService, RunOneOffValueService
from app.api.services.payslip import PayslipService
from app.api.services.role import RoleService
from app.api.services.run_participant import RunParticipantService
from app.api.services.statutory_rules import StatutoryRuleService
from app.api.services.user import UserService
from app.core.config import get_settings
from app.core.enum import Role
from app.core.exceptions import (
    AuthenticationError,
    AuthorizationError,
    ErrorCode,
    TokenExpiredError,
)
from app.core.security import Security
from app.database.session import async_session, get_session
from app.limiter import _limiter_handler

SETTINGS = get_settings()

# Auth bearer
bearer = HTTPBearer(auto_error=False)

# ------------------- DB dependency ------------------------------ #

DBSession = Annotated[AsyncSession, Depends(get_session)]


# ------------------- Redis dependency ------------------------------ #
async def get_redis_client(request: Request) -> Redis:
    redis_client: Redis = request.app.state.redis
    return redis_client


RedisDep = Annotated[Redis, Depends(get_redis_client)]


# ------------------- Security dependency ------------------------------ #
async def get_security() -> Security:
    return Security()


SecurityDep = Annotated[Security, Depends(get_security)]

#  ------------------- Repo dependency ----------------------------- #


async def get_user_repo(session: DBSession) -> UserRepository:
    return UserRepository(async_session=session)


async def get_redis_repo(redis: RedisDep) -> RedisRepository:
    return RedisRepository(async_redis=redis)



async def get_email_repo(session: DBSession) -> EmailRepository:
    return EmailRepository(async_session=session)


async def get_employee_repo(session: DBSession) -> EmployeeRepository:
    return EmployeeRepository(async_session=session)


async def get_employment_period_repo(
    session: DBSession,
) -> EmploymentPeriodRepository:
    return EmploymentPeriodRepository(async_session=session)


async def get_employee_pay_repo(session: DBSession) -> EmployeePayRepository:
    return EmployeePayRepository(async_session=session)


async def get_organization_repo(session: DBSession) -> OrganizationRepository:
    return OrganizationRepository(async_session=session)


async def get_invite_repo(session: DBSession) -> InviteRepository:
    return InviteRepository(async_session=session)


async def get_role_repo(session: DBSession) -> RoleRepository:
    return RoleRepository(async_session=session)


async def get_statutory_rule_repo(session: DBSession) -> StatutoryRuleRepository:
    return StatutoryRuleRepository(async_session=session)


async def get_payroll_run_repo(session: DBSession) -> PayrollRunRepository:
    return PayrollRunRepository(async_session=session)


async def get_run_one_off_value_repo(
    session: DBSession,
) -> RunOneOffValueRepository:
    return RunOneOffValueRepository(async_session=session)


async def get_run_participant_repo(session: DBSession) -> RunParticipantRepository:
    return RunParticipantRepository(async_session=session)


async def get_adjustment_repo(session: DBSession) -> AdjustmentRepository:
    return AdjustmentRepository(async_session=session)


async def get_idempotency_key_repo(
    session: DBSession,
) -> RequestIdempotencyKeyRepository:
    return RequestIdempotencyKeyRepository(async_session=session)


async def get_run_state_log_repo(session: DBSession) -> RunStateLogRepository:
    return RunStateLogRepository(async_session=session)


async def get_payslip_repo(session: DBSession) -> PayslipRepository:
    return PayslipRepository(async_session=session)


async def get_payslip_segment_repo(session: DBSession) -> PayslipSegmentRepository:
    return PayslipSegmentRepository(async_session=session)


async def get_unit_of_work(session: DBSession) -> UnitOfWorkRepository:
    return UnitOfWorkRepository(async_session=session)


UserRepo = Annotated[UserRepository, Depends(get_user_repo)]
RedisRepo = Annotated[RedisRepository, Depends(get_redis_repo)]
EmailRepo = Annotated[EmailRepository, Depends(get_email_repo)]
EmployeeRepo = Annotated[EmployeeRepository, Depends(get_employee_repo)]
EmploymentPeriodRepo = Annotated[
    EmploymentPeriodRepository, Depends(get_employment_period_repo)
]
EmployeePayRepo = Annotated[EmployeePayRepository, Depends(get_employee_pay_repo)]
OrganizationRepo = Annotated[OrganizationRepository, Depends(get_organization_repo)]
InviteRepo = Annotated[InviteRepository, Depends(get_invite_repo)]
RoleRepo = Annotated[RoleRepository, Depends(get_role_repo)]
StatutoryRuleRepo = Annotated[StatutoryRuleRepository, Depends(get_statutory_rule_repo)]
PayrollRunRepo = Annotated[PayrollRunRepository, Depends(get_payroll_run_repo)]
RunOneOffValueRepo = Annotated[
    RunOneOffValueRepository, Depends(get_run_one_off_value_repo)
]
RunParticipantRepo = Annotated[
    RunParticipantRepository, Depends(get_run_participant_repo)
]
AdjustmentRepo = Annotated[AdjustmentRepository, Depends(get_adjustment_repo)]
IdempotencyKeyRepo = Annotated[
    RequestIdempotencyKeyRepository, Depends(get_idempotency_key_repo)
]
RunStateLogRepo = Annotated[RunStateLogRepository, Depends(get_run_state_log_repo)]
PayslipRepo = Annotated[PayslipRepository, Depends(get_payslip_repo)]
PayslipSegmentRepo = Annotated[
    PayslipSegmentRepository, Depends(get_payslip_segment_repo)
]
UnitOfWorkRepo = Annotated[UnitOfWorkRepository, Depends(get_unit_of_work)]

# --------------------- Event Bus ------------------------------------ #


async def get_event_bus(redis: RedisDep):
    return EventBus(async_redis=redis)


EventBusDep = Annotated[EventBus, Depends(get_event_bus)]

#  -------------------- Service dependency ---------------------------- #


async def get_user_service(user_repo: UserRepo, redis_repo: RedisRepo) -> UserService:
    return UserService(user_repo=user_repo, redis_repo=redis_repo)


async def get_dashboard_service() -> DashBoardService:
    # the dashboard runs its queries in parallel, one session each
    return DashBoardService(session_maker=async_session)


async def get_employee_service(
    employee_repo: EmployeeRepo, redis_repo: RedisRepo
) -> EmployeeService:
    return EmployeeService(employee_repo=employee_repo, redis_repo=redis_repo)


async def get_employment_period_service(
    employment_period_repo: EmploymentPeriodRepo,
) -> EmploymentPeriodService:
    return EmploymentPeriodService(employment_period_repo=employment_period_repo)


async def get_email_service(email_repo: EmailRepo) -> EmailService:
    return EmailService(email_repo=email_repo)


async def get_organization_service(
    organization_repo: OrganizationRepo,
) -> OrganizationService:
    return OrganizationService(organization_repo=organization_repo)


async def get_role_service(role_repo: RoleRepo) -> RoleService:
    return RoleService(role_repo=role_repo)


async def get_statutory_rule_service(
    statutory_rule_repo: StatutoryRuleRepo,
) -> StatutoryRuleService:
    return StatutoryRuleService(statutory_rule_repo=statutory_rule_repo)


async def get_payroll_run_service(
    payroll_run_repo: PayrollRunRepo, redis_repo: RedisRepo
) -> PayrollRunService:
    return PayrollRunService(
        payroll_run_repo=payroll_run_repo,
        redis_repo=redis_repo,
    )


async def get_employee_pay_service(
    employee_pay_repo: EmployeePayRepo,
) -> EmployeePayService:
    return EmployeePayService(employee_pay_repo=employee_pay_repo)


async def get_run_one_off_value_service(
    run_one_off_value_repo: RunOneOffValueRepo,
) -> RunOneOffValueService:
    return RunOneOffValueService(run_one_off_value_repo=run_one_off_value_repo)


async def get_run_participant_service(
    run_participant_repo: RunParticipantRepo,
) -> RunParticipantService:
    return RunParticipantService(run_participant_repo=run_participant_repo)


async def get_adjustment_service(adjustment_repo: AdjustmentRepo) -> AdjustmentService:
    return AdjustmentService(
        adjustment_repo=adjustment_repo,
    )


async def get_idempotency_key_service(
    idempotency_key_repo: IdempotencyKeyRepo,
) -> RequestIdempotencyKeyService:
    return RequestIdempotencyKeyService(idempotency_key_repo=idempotency_key_repo)


async def get_payslip_service(payslip_repo: PayslipRepo) -> PayslipService:
    return PayslipService(payslip_repo=payslip_repo)


async def get_invite_service(
    security: SecurityDep, invite_repo: InviteRepo, redis_repo: RedisRepo
) -> InviteService:
    return InviteService(
        security=security, invite_repo=invite_repo, redis_repo=redis_repo
    )


async def get_auth_service(redis_repo: RedisRepo) -> AuthService:
    return AuthService(redis_repo=redis_repo)


async def get_otp_service(security: SecurityDep, redis_repo: RedisRepo) -> OtpService:
    return OtpService(security=security, redis_repo=redis_repo)


async def get_event_service(event_bus: EventBusDep):
    return EventService(event_bus)


async def get_log_state_service(state_repo: RunStateLogRepo):
    return RunStateLogService(repo=state_repo)


DashboardServiceDep = Annotated[DashBoardService, Depends(get_dashboard_service)]
EventServiceDep = Annotated[EventService, Depends(get_event_service)]
OtpServiceDep = Annotated[OtpService, Depends(get_otp_service)]
AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]
UserServiceDep = Annotated[UserService, Depends(get_user_service)]
EmailServiceDep = Annotated[EmailService, Depends(get_email_service)]
EmployeeServiceDep = Annotated[EmployeeService, Depends(get_employee_service)]
EmploymentPeriodServiceDep = Annotated[
    EmploymentPeriodService, Depends(get_employment_period_service)
]
EmployeePayServiceDep = Annotated[EmployeePayService, Depends(get_employee_pay_service)]
OrganizationServiceDep = Annotated[
    OrganizationService, Depends(get_organization_service)
]
RoleServiceDep = Annotated[RoleService, Depends(get_role_service)]
StatutoryRuleServiceDep = Annotated[
    StatutoryRuleService, Depends(get_statutory_rule_service)
]
InviteServiceDep = Annotated[InviteService, Depends(get_invite_service)]
PayrollRunServiceDep = Annotated[PayrollRunService, Depends(get_payroll_run_service)]
RunOneOffValueServiceDep = Annotated[
    RunOneOffValueService, Depends(get_run_one_off_value_service)
]
RunParticipantServiceDep = Annotated[
    RunParticipantService, Depends(get_run_participant_service)
]
AdjustmentServiceDep = Annotated[AdjustmentService, Depends(get_adjustment_service)]
IdempotencyKeyServiceDep = Annotated[
    RequestIdempotencyKeyService, Depends(get_idempotency_key_service)
]
PayslipServiceDep = Annotated[PayslipService, Depends(get_payslip_service)]
RunStateLogServiceDep = Annotated[RunStateLogService, Depends(get_log_state_service)]

# ------------------------ Auth dependency ---------------------------- #


async def _decode_credentials(
    security: SecurityDep,
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer)],
) -> dict:
    if not credentials:
        sentry_logger.warning("Access token not received")
        raise AuthenticationError(
            code=ErrorCode.TOKEN_MISSING, details={"reason": "Access Token Missing"}
        )

    try:
        claims: dict = await security.decode_token(
            credentials.credentials, SETTINGS.ACCESS_TOKEN_SECRET_KEY, "access"
        )
    except TokenExpiredError as exc:
        sentry_logger.warning("Expired access token received")
        raise AuthenticationError(
            code=ErrorCode.TOKEN_EXPIRED, details={"reason": "Access Token Expired"}
        ) from exc

    if not claims:
        sentry_logger.warning("Invalid access token received")
        raise AuthenticationError(
            code=ErrorCode.TOKEN_INVALID, details={"reason": "Invalid Access Token"}
        )

    return claims


AccessTokenClaims = Annotated[dict, Depends(_decode_credentials)]


async def get_current_user(
    user_service: UserServiceDep,
    claims: AccessTokenClaims,
) -> User:
    user: User = await user_service.get_user(
        id=claims.get("sub"), with_role=True, is_verified=True
    )
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


async def get_current_active_user(curr_user: CurrentUser):
    user_id = curr_user.id
    is_active = curr_user.is_active

    if is_active is False:
        sentry_logger.warning("User {user_id} is inactive", user_id=user_id)
        raise AuthorizationError(
            code=ErrorCode.USER_INACTIVE, details={"reason": "Inactive user"}
        )
    return curr_user


CurrentActiveUser = Annotated[User, Depends(get_current_active_user)]


async def get_current_cached_user(
    user_service: UserServiceDep,
    claims: AccessTokenClaims,
):
    filters: dict = {"id": claims.get("sub")}
    user: CachedUser | None = await user_service.get_cached_user(**filters)

    if not user:
        filters["is_verified"] = True
        user = await user_service.get_user(with_role=True, **filters)

        await user_service.cache_user(user)
    return user


CurrentCachedUser = Annotated[CachedUser | User, Depends(get_current_cached_user)]


async def get_current_active_cached_user(cached_user: CurrentCachedUser):
    if cached_user.is_active is False:
        sentry_logger.warning("User {user_id} is inactive", user_id=cached_user.id)
        raise AuthorizationError(
            code=ErrorCode.USER_INACTIVE, details={"reason": "Inactive user"}
        )
    return cached_user


CurrentActiveCachedUser = Annotated[User, Depends(get_current_active_cached_user)]


def require_roles(roles: list[Role]):
    async def role_checker(active_user: CurrentActiveCachedUser):
        if hasattr(active_user.role, "value"):
            if active_user.role.value not in roles:
                raise AuthorizationError(code=ErrorCode.NOT_PERMITTED)
        else:
            if active_user.role.name not in roles:
                raise AuthorizationError(code=ErrorCode.NOT_PERMITTED)

        return active_user

    return role_checker


# ------------------------ Limiter -------------------------------- #
write_limiter = Depends(
    _limiter_handler(
        key=SETTINGS.WRITE_LIMIT_KEY, limit=10, unit="minutes", multiplier=15
    )
)
read_limiter = Depends(
    _limiter_handler(
        key=SETTINGS.READ_LIMIT_KEY, limit=10, unit="minutes", multiplier=1
    )
)
