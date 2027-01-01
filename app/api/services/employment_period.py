from typing import TYPE_CHECKING
from uuid import UUID

import sentry_sdk
import sentry_sdk.logger as sentry_logger

from app.api.models.employee import EmploymentPeriod as EmploymentPeriodModel
from app.api.models.user import User
from app.api.repo.employment_period import EmploymentPeriodRepository
from app.api.repo.uow import UnitOfWorkRepository
from app.api.schemas.employee import EmploymentPeriod as EmploymentPeriodSchema
from app.api.schemas.employee import (
    EmploymentPeriodResponse,
    EmploymentPeriodUpdate,
)
from app.api.schemas.log import EmployeeLogInDb
from app.api.schemas.user import CachedUser
from app.core.enum import AppLog
from app.core.exceptions import (
    ActiveEmploymentPeriodError,
    InvalidEmploymentPeriodError,
    NotFoundError,
    ServerError,
)
from app.worker.tasks.log import log_event

if TYPE_CHECKING:
    # only in annotations; a runtime import would be circular
    from app.api.services.employee import EmployeeService


class EmploymentPeriodService:
    def __init__(self, employment_period_repo: EmploymentPeriodRepository):
        self._employment_period_repo = employment_period_repo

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

    async def create_employment_period(
        self,
        curr_user: User | CachedUser,
        employee_id: UUID,
        employee_service: EmployeeService,
        employment_period: EmploymentPeriodSchema,
        uow: UnitOfWorkRepository,
    ) -> EmploymentPeriodResponse:
        org_id = curr_user.organization_id
        user_id = curr_user.id

        self._employment_period_repo = uow.repo(EmploymentPeriodRepository)
        await self._employment_period_repo.set_org_id_async(org_id)

        try:
            await employee_service.get_org_employee(employee_id, org_id)

            latest_period: (
                EmploymentPeriodModel | None
            ) = await self._employment_period_repo.get_latest_employment_period(
                employee_id, org_id
            )

            if latest_period and latest_period.end_date is None:
                sentry_logger.warning(
                    "Active employment period exists for employee {employee_id}",
                    employee_id=employee_id,
                    details={"org_id": org_id},
                )
                raise ActiveEmploymentPeriodError()

            if (
                latest_period
                and latest_period.end_date is not None
                and employment_period.start_date < latest_period.end_date
            ):
                sentry_logger.warning(
                    "New employment period overlaps the latest period for employee "
                    "{employee_id}",
                    employee_id=employee_id,
                    details={"org_id": org_id},
                )
                raise InvalidEmploymentPeriodError(
                    reason=(
                        "start_date must be on or after the latest employment "
                        "period's end_date"
                    )
                )

            period_db = EmploymentPeriodModel(
                employee_id=employee_id,
                organization_id=org_id,
                **employment_period.model_dump(),
            )
            period_db = self._employment_period_repo.add(model=period_db)

            await self._employment_period_repo.commit()
            await self._employment_period_repo.refresh(period_db)

            self._log_employee(
                EmployeeLogInDb(
                    reason=f"Employment period created for employee {employee_id}",
                    current_values=EmploymentPeriodResponse.model_validate(
                        period_db
                    ).model_dump(mode="json"),
                    organization_id=org_id,
                    created_by=user_id,
                    employee_id=employee_id,
                )
            )

            sentry_logger.info(
                "Employment period for employee {employee_id} created",
                employee_id=employee_id,
                details={"org_id": org_id},
            )
            return EmploymentPeriodResponse.model_validate(period_db)
        except ActiveEmploymentPeriodError, InvalidEmploymentPeriodError, NotFoundError:
            raise
        except Exception as exc:
            await self._employment_period_repo.rollback()

            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while creating employment period for employee "
                "{employee_id}",
                employee_id=employee_id,
                details={"org_id": org_id},
            )
            raise ServerError() from exc

    async def update_employment_period(
        self,
        curr_user: User | CachedUser,
        employee_id: UUID,
        employee_service: EmployeeService,
        employment_period_update: EmploymentPeriodUpdate,
        uow: UnitOfWorkRepository,
    ) -> EmploymentPeriodResponse:
        user_id = curr_user.id
        org_id = curr_user.organization_id

        self._employment_period_repo = uow.repo(EmploymentPeriodRepository)
        await self._employment_period_repo.set_org_id_async(org_id)

        try:
            await employee_service.get_org_employee(employee_id, org_id)

            period: (
                EmploymentPeriodModel | None
            ) = await self._employment_period_repo.get_record(
                employee_id=employee_id,
                organization_id=org_id,
                end_date=None,
            )

            if not period:
                sentry_logger.warning(
                    "Active employment period not found for employee {employee_id}",
                    employee_id=employee_id,
                    details={"org_id": org_id},
                )
                raise NotFoundError(entity="EmploymentPeriod")

            if employment_period_update.end_date < period.start_date:
                sentry_logger.warning(
                    "Invalid employment period end_date for employee {employee_id}",
                    employee_id=employee_id,
                    details={"org_id": org_id},
                )
                raise InvalidEmploymentPeriodError()

            prev_period = period
            period.end_date = employment_period_update.end_date

            await self._employment_period_repo.commit()
            await self._employment_period_repo.refresh(period)

            self._log_employee(
                EmployeeLogInDb(
                    reason=f"Employment period updated for employee {employee_id}",
                    previous_values=EmploymentPeriodResponse.model_validate(
                        prev_period
                    ).model_dump(mode="json"),
                    current_values=EmploymentPeriodResponse.model_validate(
                        period
                    ).model_dump(mode="json"),
                    organization_id=org_id,
                    created_by=user_id,
                    employee_id=employee_id,
                )
            )

            sentry_logger.info(
                "Employment period for employee {employee_id} updated",
                employee_id=employee_id,
                details={"org_id": org_id},
            )
            return EmploymentPeriodResponse.model_validate(period)
        except NotFoundError, InvalidEmploymentPeriodError:
            raise
        except Exception as exc:
            await self._employment_period_repo.rollback()

            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while updating employment period for employee "
                "{employee_id}",
                employee_id=employee_id,
                details={"org_id": org_id},
            )
            raise ServerError() from exc

    async def create_employment_period_record(
        self,
        employee_id: UUID,
        organization_id: UUID,
        employment_period: EmploymentPeriodSchema,
        commit: bool = False,
    ) -> EmploymentPeriodModel:
        try:
            period_db = EmploymentPeriodModel(
                employee_id=employee_id,
                organization_id=organization_id,
                **employment_period.model_dump(),
            )
            period_db = self._employment_period_repo.add(model=period_db)

            if commit:
                await self._employment_period_repo.commit()
            else:
                await self._employment_period_repo.flush()

            await self._employment_period_repo.refresh(period_db)

            return period_db
        except Exception as exc:
            if commit:
                await self._employment_period_repo.rollback()

            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while creating employment period for employee "
                "{employee_id}",
                employee_id=employee_id,
            )
            raise ServerError() from exc
