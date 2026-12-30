import asyncio
from decimal import Decimal
from uuid import UUID

import sentry_sdk
import sentry_sdk.logger as sentry_logger
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.models.user import User
from app.api.repo.dashboard import DashboardRepository
from app.api.schemas.dashboard import (
    Change,
    CostBreakdown,
    DashboardQueryParams,
    DashboardResponse,
    EmployeeActivity,
    Headline,
    NetPayBand,
    NetPayDistribution,
    PayrollChange,
    PayrollTrendPerMonth,
    PendingWork,
)
from app.api.schemas.user import CachedUser
from app.core.config import get_settings
from app.core.exceptions import ServerError

SETTINGS = get_settings()

EMPTY_NET_PAY_BANDS = [
    {"lower_bound": 0, "upper_bound": 99_999, "employee_count": 0},
    {"lower_bound": 100_000, "upper_bound": 199_999, "employee_count": 0},
    {"lower_bound": 200_000, "upper_bound": 299_999, "employee_count": 0},
    {"lower_bound": 300_000, "upper_bound": 399_999, "employee_count": 0},
    {"lower_bound": 400_000, "upper_bound": 499_999, "employee_count": 0},
    {"lower_bound": 500_000, "upper_bound": 599_999, "employee_count": 0},
    {"lower_bound": 600_000, "upper_bound": 699_999, "employee_count": 0},
    {"lower_bound": 700_000, "upper_bound": 799_999, "employee_count": 0},
    {"lower_bound": 800_000, "upper_bound": 899_999, "employee_count": 0},
    {"lower_bound": 900_000, "upper_bound": 999_999, "employee_count": 0},
]


class DashBoardService:
    """An AsyncSession can only run one query at a time, so each dashboard query
    opens its own session to let asyncio.gather run them together"""

    def __init__(self, session_maker: async_sessionmaker[AsyncSession]):
        self._session_maker = session_maker

    async def _get_totals(self, org_id: UUID, query_params: DashboardQueryParams):
        async with self._session_maker() as session:
            dashboard_repo = DashboardRepository(async_session=session)
            await dashboard_repo.set_org_id_async(org_id)
            return await dashboard_repo.get_totals(org_id, query_params)

    async def _get_cost_breakdown(self, org_id: UUID):
        async with self._session_maker() as session:
            dashboard_repo = DashboardRepository(async_session=session)
            await dashboard_repo.set_org_id_async(org_id)
            return await dashboard_repo.cost_breakdown(org_id)

    async def _get_change(self, org_id: UUID):
        async with self._session_maker() as session:
            dashboard_repo = DashboardRepository(async_session=session)
            await dashboard_repo.set_org_id_async(org_id)
            return await dashboard_repo.change(org_id)

    async def _get_trend(self, org_id: UUID, query_params: DashboardQueryParams):
        async with self._session_maker() as session:
            dashboard_repo = DashboardRepository(async_session=session)
            await dashboard_repo.set_org_id_async(org_id)
            return await dashboard_repo.trend(org_id, query_params)

    async def _get_net_pay_distribution(self, org_id: UUID):
        async with self._session_maker() as session:
            dashboard_repo = DashboardRepository(async_session=session)
            await dashboard_repo.set_org_id_async(org_id)
            return await dashboard_repo.net_pay_distribution(org_id)

    @staticmethod
    def _change(current: Decimal, previous: Decimal) -> Change:
        change = current - previous

        # no previous run to compare with
        if not previous:
            return Change(change=change, change_percent=Decimal("0.00"))

        change_percent = (change / previous) * 100
        return Change(
            change=change, change_percent=change_percent.quantize(Decimal("0.01"))
        )

    async def get_dashboard(
        self, curr_user: User | CachedUser, query_params: DashboardQueryParams
    ) -> DashboardResponse:
        org_id = curr_user.organization_id

        try:
            totals, cost_breakdown, change, trend, distribution = await asyncio.gather(
                self._get_totals(org_id, query_params),
                self._get_cost_breakdown(org_id),
                self._get_change(org_id),
                self._get_trend(org_id, query_params),
                self._get_net_pay_distribution(org_id),
                return_exceptions=True,
            )

            # gather returns every failure instead of stopping at the first;
            # report each one, then fail the request
            errors = [
                result
                for result in (totals, cost_breakdown, change, trend, distribution)
                if isinstance(result, Exception)
            ]

            if errors:
                for error in errors:
                    sentry_sdk.capture_exception(error)
                sentry_logger.error(
                    "{count} dashboard queries failed",
                    count=len(errors),
                    details={"org_id": org_id},
                )
                raise ServerError() from errors[0]

            headline_json, pending_work_json, employee_activity_json = totals[0]
            headline = Headline.model_validate(headline_json[0])
            pending_work = PendingWork.model_validate(pending_work_json[0])

            # each entry carries its month
            employee_activity = {
                activity["month"]: EmployeeActivity.model_validate(activity)
                for activity in employee_activity_json
            }

            # latest finalised run's summary first, then the one before it;
            # a new org has neither
            current = change[0] if change else {}
            previous = change[1] if len(change) > 1 else {}

            current_employer_cost = Decimal(current.get("total_gross", 0)) + Decimal(
                current.get("total_employer_pension", 0)
            )
            previous_employer_cost = Decimal(previous.get("total_gross", 0)) + Decimal(
                previous.get("total_employer_pension", 0)
            )

            payroll_change = PayrollChange(
                total_payslips=self._change(
                    Decimal(current.get("total_payslips", 0)),
                    Decimal(previous.get("total_payslips", 0)),
                ),
                total_gross=self._change(
                    Decimal(current.get("total_gross", 0)),
                    Decimal(previous.get("total_gross", 0)),
                ),
                total_net=self._change(
                    Decimal(current.get("total_net", 0)),
                    Decimal(previous.get("total_net", 0)),
                ),
                total_paye=self._change(
                    Decimal(current.get("total_paye", 0)),
                    Decimal(previous.get("total_paye", 0)),
                ),
                employer_cost=self._change(
                    current_employer_cost, previous_employer_cost
                ),
            )

            payslip_cost, one_off_cost, adjustment_cost = cost_breakdown[0]
            cost = CostBreakdown(
                **payslip_cost[0],
                **one_off_cost[0],
                **adjustment_cost[0],
                # the breakdown and the headline both cover the latest finalised run
                employer_pension=headline.total_employer_pension,
            )

            # a month with no finalised run has no payslips
            payroll_trend = [
                PayrollTrendPerMonth.model_validate(
                    {**month._mapping, "has_run": month.total_payslips > 0}
                )
                for month in trend
            ]

            # the repo returns exact numerics; divide and round here, the same
            # way the app rounds all money (no payslips: both are 0)
            net_pay_stats = distribution[0]
            average_net = (
                net_pay_stats.total_net_pay / net_pay_stats.net_pay_count
                if net_pay_stats.net_pay_count
                else Decimal("0.00")
            )
            # the lower and upper middle values are the same for an odd count
            median_net = (
                (net_pay_stats.lower_median_net_pay + net_pay_stats.upper_median_net_pay)
                / 2
                if net_pay_stats.net_pay_count
                else Decimal("0.00")
            )

            net_pay_distribution = NetPayDistribution(
                pay_bands=[
                    NetPayBand.model_validate(band)
                    for row in distribution
                    # no payslips (e.g. a new org): every band, empty
                    for band in row.net_pay_distribution or EMPTY_NET_PAY_BANDS
                ],
                average_net=average_net.quantize(
                    Decimal(SETTINGS.ROUNDING_PLACES), rounding=SETTINGS.ROUNDING
                ),
                median_net=median_net.quantize(
                    Decimal(SETTINGS.ROUNDING_PLACES), rounding=SETTINGS.ROUNDING
                ),
            )

            sentry_logger.info(
                "Dashboard retrieved for {from_date} to {to_date}",
                from_date=str(query_params.from_date),
                to_date=str(query_params.to_date),
                details={"org_id": org_id},
            )
            return DashboardResponse(
                headline=headline,
                payroll_change=payroll_change,
                payroll_trend=payroll_trend,
                employee_activity=employee_activity,
                cost_breakdown=cost,
                net_pay_distribution=net_pay_distribution,
                pending_work=pending_work,
            )
        except ServerError:
            raise
        except Exception as exc:
            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while retrieving dashboard",
                details={"org_id": org_id},
            )
            raise ServerError() from exc
