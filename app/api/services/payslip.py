from collections.abc import Sequence
from decimal import Decimal
from uuid import UUID

import sentry_sdk
import sentry_sdk.logger as sentry_logger

from app.api.models.payslip import Payslip
from app.api.models.user import User
from app.api.repo.payslip import PayslipRepository, PayslipSegmentRepository
from app.api.schemas.payslip import (
    PayslipLineItem,
    PayslipListQuery,
    PayslipResponse,
    PayslipResponseWithSegment,
    PayslipSegmentResponse,
)
from app.api.schemas.user import CachedUser
from app.core.config import get_settings
from app.core.enum import AdjustmentType, LineItemCategory
from app.core.exceptions import InvalidCursorError, NotFoundError, ServerError

SETTINGS = get_settings()

GROSS_COMPONENTS = ("basic", "housing", "transport", "other_allowance")

LINE_ITEM_LABELS = {
    "basic": "Basic",
    "housing": "Housing",
    "transport": "Transport",
    "other_allowance": "Other allowance",
    "bonus": "Bonus",
    "reimbursement": "Reimbursement",
    "basic_adjustment": "Basic adjustment",
    "housing_adjustment": "Housing adjustment",
    "transport_adjustment": "Transport adjustment",
    "other_allowance_adjustment": "Other allowance adjustment",
    "bonus_adjustment": "Bonus adjustment",
    "reimbursement_adjustment": "Reimbursement adjustment",
    "employee_pension": "Employee pension",
    "paye": "PAYE",
    "other_deduction": "Other deduction",
    "employer_pension": "Employer pension",
}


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
    def _line_item(code: str, category: LineItemCategory, amount) -> PayslipLineItem:
        return PayslipLineItem(
            code=code,
            label=LINE_ITEM_LABELS[code],
            category=category,
            amount=Decimal(amount).quantize(
                Decimal(SETTINGS.ROUNDING_PLACES), rounding=SETTINGS.ROUNDING
            ),
        )

    @classmethod
    def _line_items(cls, payslip: Payslip) -> list[PayslipLineItem]:
        """Built from what the payslip stored when it was calculated, so the items
        reproduce it exactly: no calculation is repeated here"""
        line_items = []

        # the prorated (paid) pay, before adjustments, across the payslip's segments
        for component in GROSS_COMPONENTS:
            paid = sum(
                Decimal((segment.prorated_pay or {}).get(component, "0.00"))
                for segment in payslip.segments or []
            )
            line_items.append(cls._line_item(component, LineItemCategory.EARNING, paid))

        if payslip.bonus:
            line_items.append(
                cls._line_item("bonus", LineItemCategory.EARNING, payslip.bonus)
            )

        # each adjustment on its own line; a decrement is a negative earning
        for adjustment in payslip.adjustments or []:
            amount = Decimal(adjustment["amount"])
            if adjustment["adjustment_type"] == AdjustmentType.DECREMENT:
                amount = -amount

            line_items.append(
                cls._line_item(
                    f"{adjustment['component_type']}_adjustment",
                    LineItemCategory.EARNING,
                    amount,
                )
            )

        # not taxable, added after tax
        if payslip.reimbursement:
            line_items.append(
                cls._line_item(
                    "reimbursement", LineItemCategory.EARNING, payslip.reimbursement
                )
            )

        line_items.append(
            cls._line_item(
                "employee_pension", LineItemCategory.DEDUCTION, payslip.employee_pension
            )
        )
        line_items.append(
            cls._line_item("paye", LineItemCategory.DEDUCTION, payslip.monthly_paye)
        )
        if payslip.other_deduction:
            line_items.append(
                cls._line_item(
                    "other_deduction",
                    LineItemCategory.DEDUCTION,
                    payslip.other_deduction,
                )
            )

        # paid by the employer on top of gross, never deducted
        line_items.append(
            cls._line_item(
                "employer_pension",
                LineItemCategory.EMPLOYER_CONTRIBUTION,
                payslip.employer_pension,
            )
        )

        return line_items

    @classmethod
    def _to_response_with_segment(cls, payslip: Payslip) -> PayslipResponseWithSegment:
        return PayslipResponseWithSegment(
            **PayslipResponse.model_validate(payslip).model_dump(mode="json"),
            segments=[
                PayslipSegmentResponse.model_validate(segment)
                for segment in payslip.segments or []
            ],
            line_items=cls._line_items(payslip),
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
