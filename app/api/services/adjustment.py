from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID, uuid7

import sentry_sdk
import sentry_sdk.logger as sentry_logger

from app.api.models.user import User
from app.api.repo.adjustment import AdjustmentRepository
from app.api.repo.payslip import PayslipRepository
from app.api.schemas.adjustment import (
    AdjustmentCreate,
    AdjustmentInDb,
    AdjustmentListQuery,
    AdjustmentResponse,
)
from app.api.schemas.log import AdjustmentLogInDb
from app.api.schemas.user import CachedUser
from app.core.enum import AdjustmentStatus, AppLog, PayrollRunStatus
from app.core.exceptions import (
    AdjustmentEmployeeNotInRunError,
    AdjustmentRunNotFinalError,
    ApproverNotEligibleError,
    EntityExistsError,
    InvalidCursorError,
    NotFoundError,
    ServerError,
)
from app.worker.tasks.log import log_event

if TYPE_CHECKING:
    from app.api.services.employee import EmployeeService
    from app.api.services.payroll_run import PayrollRunService

QUERY_EXCLUDE = {"limit", "sort", "cursor"}
FINALIZED_RUN_STATUSES = {PayrollRunStatus.APPROVED, PayrollRunStatus.PAID}


class AdjustmentService:
    def __init__(
        self,
        adjustment_repo: AdjustmentRepository,
    ):
        self._adjustment_repo = adjustment_repo

    @staticmethod
    def _log_adjustment(log: AdjustmentLogInDb):
        log_event.apply_async(
            priority=1,
            kwargs={
                "payload": {
                    "event": AppLog.ADJUSTMENT_LOG,
                    "data": log.model_dump(mode="json"),
                }
            },
        )

    def log_adjustments(self, logs: list[AdjustmentLogInDb]):
        for log in logs:
            self._log_adjustment(log)

    async def create_adjustment(
        self,
        curr_user: User | CachedUser,
        employee_service: EmployeeService,
        payroll_run_service: PayrollRunService,
        adjustment_create: AdjustmentCreate,
    ) -> AdjustmentResponse:
        org_id = curr_user.organization_id
        user_id = curr_user.id

        await self._adjustment_repo.set_org_id_async(org_id)

        try:
            await employee_service.get_employee_record(
                curr_user, adjustment_create.employee_id
            )
            run = await payroll_run_service.get_run(
                curr_user, adjustment_create.payroll_run_id, details=False
            )

            if run.run_status not in FINALIZED_RUN_STATUSES:
                sentry_logger.warning(
                    "Adjustment must target an approved or paid run",
                    payroll_run_id=adjustment_create.payroll_run_id,
                    run_status=run.run_status,
                    details={"org_id": org_id},
                )
                raise AdjustmentRunNotFinalError(run_status=run.run_status)

            # same session, so the lookup runs in this transaction and tenant
            payslip_repo = PayslipRepository(
                async_session=self._adjustment_repo.async_session
            )
            if not await payslip_repo.has_payslip(
                adjustment_create.payroll_run_id, adjustment_create.employee_id, org_id
            ):
                sentry_logger.warning(
                    "Employee {employee_id} has no payslip in run {run_id}",
                    employee_id=adjustment_create.employee_id,
                    run_id=adjustment_create.payroll_run_id,
                    details={"org_id": org_id},
                )
                raise AdjustmentEmployeeNotInRunError()

            adjustment = await self._adjustment_repo.create_adjustment(
                AdjustmentInDb(
                    id=uuid7(),
                    organization_id=org_id,
                    created_by=user_id,
                    **adjustment_create.model_dump(),
                )
            )

            if not adjustment:
                sentry_logger.warning(
                    "Adjustment already exists for employee and component",
                    employee_id=adjustment_create.employee_id,
                    payroll_run_id=adjustment_create.payroll_run_id,
                    component_type=adjustment_create.component_type,
                    details={"org_id": org_id},
                )
                raise EntityExistsError(
                    entity="Adjustment",
                    entity_property="component_type",
                    entity_value=adjustment_create.component_type,
                )

            await self._adjustment_repo.commit()
            await self._adjustment_repo.refresh(adjustment)

            adjustment_response = AdjustmentResponse.model_validate(adjustment)
            self._log_adjustment(
                AdjustmentLogInDb(
                    reason=f"Adjustment {adjustment.id} created",
                    current_values=adjustment_response.model_dump(mode="json"),
                    organization_id=org_id,
                    created_by=user_id,
                    employee_id=adjustment.employee_id,
                    adjustment_id=adjustment.id,
                )
            )

            sentry_logger.info(
                "Adjustment {adjustment_id} created",
                adjustment_id=adjustment.id,
                details={"org_id": org_id},
            )
            return adjustment_response
        except (
            NotFoundError,
            EntityExistsError,
            AdjustmentRunNotFinalError,
            AdjustmentEmployeeNotInRunError,
        ):
            raise
        except Exception as exc:
            await self._adjustment_repo.rollback()

            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while creating adjustment",
                details={"org_id": org_id},
            )
            raise ServerError() from exc

    async def apply_pending_adjustments(
        self,
        *,
        organization_id: UUID,
        user_id: UUID,
        run_id: UUID,
    ) -> list[AdjustmentLogInDb]:
        await self._adjustment_repo.set_org_id_async(organization_id)

        adjustments = await self._adjustment_repo.get_pending_adjustments(
            organization_id=organization_id
        )

        if any(adjustment.created_by == user_id for adjustment in adjustments):
            sentry_logger.warning(
                "User {user_id} created an adjustment included in payroll run "
                "{run_id} and cannot approve it",
                user_id=user_id,
                run_id=run_id,
                details={"org_id": organization_id},
            )
            raise ApproverNotEligibleError()

        adjustment_logs: list[AdjustmentLogInDb] = []

        for adjustment in adjustments:
            previous_values = AdjustmentResponse.model_validate(adjustment).model_dump(
                mode="json"
            )
            current_values = {
                **previous_values,
                "status": AdjustmentStatus.APPLIED.value,
                "applied_in_run_id": str(run_id),
            }

            adjustment_logs.append(
                AdjustmentLogInDb(
                    reason=f"Adjustment {adjustment.id} applied in run {run_id}",
                    previous_values=previous_values,
                    current_values=current_values,
                    organization_id=organization_id,
                    created_by=user_id,
                    employee_id=adjustment.employee_id,
                    adjustment_id=adjustment.id,
                )
            )

        await self._adjustment_repo.mark_adjustments_applied(
            organization_id=organization_id,
            ids=[adjustment.id for adjustment in adjustments],
            run_id=run_id,
        )

        return adjustment_logs

    async def get_adjustment(
        self, curr_user: User | CachedUser, adjustment_id: UUID
    ) -> AdjustmentResponse:
        org_id = curr_user.organization_id
        await self._adjustment_repo.set_org_id_async(org_id)

        try:
            adjustment = await self._adjustment_repo.get_record(
                id=adjustment_id, organization_id=org_id
            )

            if not adjustment:
                sentry_logger.warning(
                    "Adjustment not found",
                    adjustment_id=adjustment_id,
                    details={"org_id": org_id},
                )
                raise NotFoundError(entity="Adjustment")

            sentry_logger.info(
                "Adjustment {adjustment_id} retrieved",
                adjustment_id=adjustment_id,
                details={"org_id": org_id},
            )
            return AdjustmentResponse.model_validate(adjustment)
        except NotFoundError:
            raise
        except Exception as exc:
            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while retrieving adjustment",
                adjustment_id=adjustment_id,
                details={"org_id": org_id},
            )
            raise ServerError() from exc

    async def get_adjustments(
        self,
        curr_user: User | CachedUser,
        list_query: AdjustmentListQuery,
    ) -> tuple[list[AdjustmentResponse], str | None]:
        org_id = curr_user.organization_id
        await self._adjustment_repo.set_org_id_async(org_id)

        try:
            filters: dict = list_query.model_dump(
                exclude=QUERY_EXCLUDE, exclude_none=True
            )
            filters["organization_id"] = org_id

            records: dict = await self._adjustment_repo.get_adjustments(
                list_query, **filters
            )

            cursor, adjustments = records.get("cursor"), records.get("data")

            if not adjustments:
                sentry_logger.warning(
                    "Adjustments not found", details={"org_id": org_id}
                )
                raise NotFoundError(entity="Adjustments")

            sentry_logger.info("Adjustments retrieved", details={"org_id": org_id})
            return [
                AdjustmentResponse.model_validate(adjustment)
                for adjustment in adjustments
            ], cursor
        except NotFoundError, InvalidCursorError:
            raise
        except Exception as exc:
            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while retrieving adjustments",
                details={"org_id": org_id},
            )
            raise ServerError() from exc
