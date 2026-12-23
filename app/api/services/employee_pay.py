from __future__ import annotations

from calendar import monthrange
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING
from uuid import UUID

import sentry_sdk
import sentry_sdk.logger as sentry_logger

from app.api.models.employee import EmployeePay as EmployeePayModel
from app.api.models.user import User
from app.api.repo.employee_pay import EmployeePayRepository
from app.api.schemas.employee import EmployeePay as EmployeePaySchema
from app.api.schemas.employee import (
    EmployeePayInDb,
    EmployeePayResponse,
    EmployeePayVoid,
)
from app.api.schemas.log import EmployeeLogInDb
from app.api.schemas.user import CachedUser
from app.core.enum import AppLog
from app.core.exceptions import (
    EmployeePayExistsError,
    EmployeePayVoidNotAllowedError,
    EmployeeStatusError,
    InvalidEmployeePayEffectiveFromError,
    NotFoundError,
    ServerError,
)
from app.worker.tasks.log import log_event
lazy from app.api.services.employee import EmployeeService

if TYPE_CHECKING:
    from app.api.services.payroll_run import PayrollRunService


class EmployeePayService:
    def __init__(self, employee_pay_repo: EmployeePayRepository):
        self._employee_pay_repo = employee_pay_repo

    @staticmethod
    def _log_employee(log: EmployeeLogInDb):
        log_event.apply_async(
            priority=1,
            kwargs={
                "payload": {
                    "event": AppLog.EMPLOYEE_LOG,
                    "data": log.model_dump(mode="json"),
                }
            },
        )

    async def create_employee_pay(
        self,
        curr_user: User | CachedUser,
        employee_id: UUID,
        employee_service: EmployeeService,
        employee_pay: EmployeePaySchema,
        payroll_run_service: PayrollRunService,
    ) -> EmployeePayResponse:
        org_id = curr_user.organization_id
        user_id = curr_user.id

        await self._employee_pay_repo.set_org_id_async(org_id)

        try:
            await employee_service.get_org_employee(
                employee_id, org_id, require_active=True
            )

            latest_run = await payroll_run_service.get_latest_finalized_run(curr_user)

            if latest_run:
                run_period_last_day = date(
                    latest_run.period.year,
                    latest_run.period.month,
                    monthrange(latest_run.period.year, latest_run.period.month)[1],
                )

                if employee_pay.effective_from <= run_period_last_day:
                    sentry_logger.warning(
                        "Pay effective_from falls on or before the latest approved "
                        "or paid run period",
                        effective_from=employee_pay.effective_from,
                        details={"org_id": org_id},
                    )
                    raise InvalidEmployeePayEffectiveFromError(
                        reason=(
                            "effective_from must be after the last day of "
                            "the latest approved or paid payroll run's period"
                        )
                    )

            pay_in_db = EmployeePayInDb(
                employee_id=employee_id,
                organization_id=org_id,
                created_by=user_id,
                **employee_pay.model_dump(),
            )

            pay_db: (
                EmployeePayModel | None
            ) = await self._employee_pay_repo.create_employee_pay(
                pay_in_db,
                employee_id=employee_id,
                organization_id=org_id,
            )

            if not pay_db:
                sentry_logger.warning(
                    "Pay with effective_from {effective_from} already exists for "
                    "employee {employee_id}",
                    effective_from=employee_pay.effective_from,
                    employee_id=employee_id,
                    details={"org_id": org_id},
                )
                raise EmployeePayExistsError(effective_from=employee_pay.effective_from)

            await self._employee_pay_repo.commit()
            await self._employee_pay_repo.refresh(pay_db)

            self._log_employee(
                EmployeeLogInDb(
                    reason=f"Employee pay version {pay_db.version} created for "
                    f"employee {employee_id}",
                    current_values=EmployeePayResponse.model_validate(
                        pay_db
                    ).model_dump(mode="json"),
                    organization_id=org_id,
                    created_by=user_id,
                    employee_id=employee_id,
                )
            )

            sentry_logger.info(
                "Pay for employee {employee_id} created",
                employee_id=employee_id,
                details={"org_id": org_id},
            )
            return EmployeePayResponse.model_validate(pay_db)
        except (
            EmployeePayExistsError,
            InvalidEmployeePayEffectiveFromError,
            NotFoundError,
            EmployeeStatusError,
        ):
            raise
        except Exception as exc:
            await self._employee_pay_repo.rollback()

            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while creating pay for employee {employee_id}",
                employee_id=employee_id,
                details={"org_id": org_id},
            )
            raise ServerError() from exc

    async def void_employee_pay(
        self,
        curr_user: User | CachedUser,
        employee_id: UUID,
        pay_id: UUID,
        employee_service: EmployeeService,
        employee_pay_void: EmployeePayVoid,
        payroll_run_service: PayrollRunService,
    ) -> EmployeePayResponse:
        org_id = curr_user.organization_id
        user_id = curr_user.id

        await self._employee_pay_repo.set_org_id_async(org_id)

        try:
            await employee_service.get_org_employee(employee_id, org_id)

            pay: EmployeePayModel | None = await self._employee_pay_repo.get_record(
                id=pay_id,
                employee_id=employee_id,
                organization_id=org_id,
            )

            if not pay:
                sentry_logger.warning(
                    "Pay {pay_id} not found for employee {employee_id}",
                    pay_id=pay_id,
                    employee_id=employee_id,
                    details={"org_id": org_id},
                )
                raise NotFoundError(entity="EmployeePay")

            if pay.voided_at is not None:
                raise EmployeePayVoidNotAllowedError(
                    reason="This pay record has already been voided."
                )

            latest_run = await payroll_run_service.get_latest_finalized_run(curr_user)

            if latest_run:
                run_period_last_day = date(
                    latest_run.period.year,
                    latest_run.period.month,
                    monthrange(latest_run.period.year, latest_run.period.month)[1],
                )

                if pay.effective_from <= run_period_last_day:
                    sentry_logger.warning(
                        "Pay {pay_id} falls on or before the latest approved or paid "
                        "run period and cannot be voided",
                        pay_id=pay_id,
                        effective_from=pay.effective_from,
                        details={"org_id": org_id},
                    )
                    raise EmployeePayVoidNotAllowedError(
                        reason=(
                            "effective_from must be after the last day of the latest "
                            "approved or paid payroll run's period to void this pay."
                        )
                    )

            prev_pay = EmployeePayResponse.model_validate(pay)
            pay.voided_by = user_id
            pay.voided_reason = employee_pay_void.reason
            pay.voided_at = datetime.now(UTC)

            await self._employee_pay_repo.commit()
            await self._employee_pay_repo.refresh(pay)

            self._log_employee(
                EmployeeLogInDb(
                    reason=(
                        f"Employee pay version {pay.version} voided for employee "
                        f"{employee_id}: {employee_pay_void.reason}"
                    ),
                    previous_values=prev_pay.model_dump(mode="json"),
                    current_values=EmployeePayResponse.model_validate(pay).model_dump(
                        mode="json"
                    ),
                    organization_id=org_id,
                    created_by=user_id,
                    employee_id=employee_id,
                )
            )

            sentry_logger.info(
                "Pay {pay_id} for employee {employee_id} voided",
                pay_id=pay_id,
                employee_id=employee_id,
                details={"org_id": org_id},
            )
            return EmployeePayResponse.model_validate(pay)
        except NotFoundError, EmployeePayVoidNotAllowedError:
            raise
        except Exception as exc:
            await self._employee_pay_repo.rollback()

            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while voiding pay {pay_id} for employee {employee_id}",
                pay_id=pay_id,
                employee_id=employee_id,
                details={"org_id": org_id},
            )
            raise ServerError() from exc

    async def create_employee_pay_record(
        self,
        employee_id: UUID,
        organization_id: UUID,
        created_by: UUID,
        employee_pay: EmployeePaySchema,
        commit: bool = False,
    ) -> EmployeePayModel:
        try:
            pay_db = EmployeePayModel(
                employee_id=employee_id,
                organization_id=organization_id,
                created_by=created_by,
                **employee_pay.model_dump(),
            )
            pay_db = self._employee_pay_repo.add(model=pay_db)

            if commit:
                await self._employee_pay_repo.commit()
            else:
                await self._employee_pay_repo.flush()

            await self._employee_pay_repo.refresh(pay_db)

            return pay_db
        except Exception as exc:
            if commit:
                await self._employee_pay_repo.rollback()

            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while creating pay for employee {employee_id}",
                employee_id=employee_id,
            )
            raise ServerError() from exc
