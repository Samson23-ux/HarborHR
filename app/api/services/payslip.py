from collections.abc import Sequence
from uuid import UUID

import sentry_sdk
import sentry_sdk.logger as sentry_logger

from app.api.models.payslip import Payslip
from app.api.models.user import User
from app.api.repo.payslip import PayslipRepository, PayslipSegmentRepository
from app.api.schemas.payslip import (
    PayslipListQuery,
    PayslipResponse,
    PayslipResponseWithSegment,
    PayslipSegmentResponse,
)
from app.api.schemas.user import CachedUser
from app.core.exceptions import InvalidCursorError, NotFoundError, ServerError


class PayslipService:
    def __init__(self, payslip_repo: PayslipRepository):
        self._payslip_repo = payslip_repo

    async def get_negative_net_pay(self, **filters) -> Sequence[UUID]:
        return await self._payslip_repo.get_negative_net_pay(**filters)

    async def get_payslips(self, list_query: PayslipListQuery, **filters) -> dict:
        return await self._payslip_repo.get_payslips(list_query, **filters)

    async def get_employee_payslips(
        self, curr_user: User | CachedUser, list_query: PayslipListQuery
    ) -> tuple[list[PayslipResponseWithSegment], str | None]:
        org_id = curr_user.organization_id
        await self._payslip_repo.set_org_id_async(org_id)

        try:
            employee_id = curr_user.employee_id

            if not employee_id:
                sentry_logger.warning(
                    "User is not linked to an employee", details={"org_id": org_id}
                )
                raise NotFoundError(entity="Payslip")

            res = await self._payslip_repo.get_employee_payslips(
                list_query, employee_id, org_id
            )

            payslips, cursor = res["data"], res["cursor"]

            if not payslips:
                sentry_logger.warning(
                    "Payslips not found for employee",
                    details={"org_id": org_id},
                )
                raise NotFoundError(entity="Payslip")

            sentry_logger.info(
                "Payslips retrieved for employee", details={"org_id": org_id}
            )
            return [self._to_response_with_segment(p) for p in payslips], cursor
        except NotFoundError, InvalidCursorError:
            raise
        except Exception as exc:
            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while retrieving employee payslips",
                details={"org_id": org_id},
            )
            raise ServerError() from exc

    async def get_employee_payslip(
        self, curr_user: User | CachedUser, payslip_id: UUID
    ) -> PayslipResponseWithSegment:
        org_id = curr_user.organization_id
        await self._payslip_repo.set_org_id_async(org_id)

        try:
            employee_id = curr_user.employee_id

            if not employee_id:
                sentry_logger.warning(
                    "User is not linked to an employee", details={"org_id": org_id}
                )
                raise NotFoundError(entity="Payslip")

            payslip = await self._payslip_repo.get_employee_payslip(
                payslip_id, employee_id, org_id
            )

            if not payslip:
                sentry_logger.warning(
                    "Payslip not found for employee",
                    payslip_id=payslip_id,
                    details={"org_id": org_id},
                )
                raise NotFoundError(entity="Payslip")

            sentry_logger.info(
                "Payslip retrieved for employee",
                payslip_id=payslip_id,
                details={"org_id": org_id},
            )
            return self._to_response_with_segment(payslip)
        except NotFoundError:
            raise
        except Exception as exc:
            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while retrieving employee payslip",
                payslip_id=payslip_id,
                details={"org_id": org_id},
            )
            raise ServerError() from exc

    @staticmethod
    def _to_response_with_segment(payslip: Payslip) -> PayslipResponseWithSegment:
        return PayslipResponseWithSegment(
            **PayslipResponse.model_validate(payslip).model_dump(mode="json"),
            segments=[
                PayslipSegmentResponse.model_validate(segment)
                for segment in payslip.segments or []
            ],
        )

    def create_payslips(self, slips: list[dict]):
        self._payslip_repo.create_payslips(slips)

    def delete_run_payslips(self, payroll_run_id: UUID, organization_id: UUID):
        self._payslip_repo.delete_run_payslips(payroll_run_id, organization_id)


class PayslipSegmentService:
    def __init__(self, segment_repo: PayslipSegmentRepository):
        self._segment_repo = segment_repo

    def create_payslip_segments(self, segments: list[dict]):
        self._segment_repo.create_payslip_segments(segments)
