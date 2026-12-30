from datetime import UTC, datetime
from itertools import chain
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import Date, Numeric, String, cast, func, or_, select, text
from sqlalchemy.dialects.postgresql import JSONB, aggregate_order_by

from app.api.models.adjustment import Adjustment
from app.api.models.base import Base
from app.api.models.employee import EmploymentPeriod
from app.api.models.invite import Invite
from app.api.models.payroll_run import PayrollRun, RunOneOffValue
from app.api.models.payslip import Payslip, PayslipSegment
from app.api.repo.base import BaseRepository
from app.api.schemas.dashboard import DashboardQueryParams
from app.core.enum import AdjustmentStatus, InviteStatus, PayrollRunStatus

BUCKET_WIDTH = 100
NUM_BUCKETS = 10
MIN_NET_WIDTH = 0
MAX_NET_WIDTH = 1_000_000

PAYSLIP_SELECT = (
    Payslip.id,
    Payslip.gross,
    Payslip.employee_pension,
    Payslip.employer_pension,
    Payslip.monthly_paye,
    Payslip.net_pay,
)


def _get_one_off_breakdown(breakdown):
    return {
        "bonus": breakdown.c.bonus,
        "reimbursement": breakdown.c.reimbursement,
    }


def _prorated(segment, component: str):
    return cast(segment.prorated_pay[component].astext, Numeric(14, 2))


def _get_breakdown_json(breakdown):
    return {
        "basic": breakdown.c.basic,
        "housing": breakdown.c.housing,
        "transport": breakdown.c.transport,
        "other_allowance": breakdown.c.other_allowance,
    }


def _get_distribution_json(pay_num, pay_num_count):
    return {
        "lower_bound": (pay_num - 1) * BUCKET_WIDTH * 1000,
        "upper_bound": pay_num * BUCKET_WIDTH * 1000 - 1,
        "employee_count": pay_num_count,
    }


def _get_headline_json(headline):
    return {
        "total_payslips": headline.c.total_payslips,
        "total_gross": headline.c.total_gross,
        "total_employee_pension": headline.c.total_employee_pension,
        "total_employer_pension": headline.c.total_employer_pension,
        "total_paye": headline.c.total_paye,
        "total_net": headline.c.total_net,
        "employer_cost": headline.c.employer_cost,
    }


def _coalesce_sum(sum):
    return func.coalesce(sum, 0)


class DashboardRepository(BaseRepository[BaseModel, Base]):
    def _entity_to_model(self, entity):
        return super()._entity_to_model(entity)

    def _get_filters(self, **filters):
        return super()._get_filters(**filters)

    def _get_sort_fields(self, sort):
        return super()._get_sort_fields(sort)

    def _parse_cursor_value(self, val, sort_type):
        return super()._parse_cursor_value(val, sort_type)

    @staticmethod
    def _valid_run():
        return PayrollRun.run_status.in_(
            [PayrollRunStatus.APPROVED, PayrollRunStatus.PAID]
        )

    @staticmethod
    def _jsonb_select(json_object: dict, *, sort_agg: bool = False, sort_field=None):
        jsonb_object = func.jsonb_build_object(
            *chain.from_iterable(json_object.items())
        )

        if sort_agg:
            jsonb_agg = func.jsonb_agg(aggregate_order_by(jsonb_object, sort_field))
        else:
            jsonb_agg = func.jsonb_agg(jsonb_object)

        return func.coalesce(
            jsonb_agg,
            func.jsonb_build_array(),
            type_=JSONB,
        )

    @staticmethod
    def _get_month_series(query_params: DashboardQueryParams):
        return (
            func.generate_series(
                query_params.from_date.replace(day=1),
                query_params.to_date.replace(day=1),
                text("interval '1 month'"),
            )
            .table_valued("month")
            .render_derived(name="series")
        )

    @staticmethod
    def _headline_stats():
        return (
            func.count(Payslip.id).label("total_payslips"),
            cast(_coalesce_sum(func.sum(Payslip.gross)), String).label("total_gross"),
            cast(_coalesce_sum(func.sum(Payslip.employee_pension)), String).label(
                "total_employee_pension"
            ),
            cast(_coalesce_sum(func.sum(Payslip.employer_pension)), String).label(
                "total_employer_pension"
            ),
            cast(_coalesce_sum(func.sum(Payslip.monthly_paye)), String).label(
                "total_paye"
            ),
            cast(_coalesce_sum(func.sum(Payslip.net_pay)), String).label("total_net"),
            cast(
                _coalesce_sum(func.sum(Payslip.employer_pension))
                + _coalesce_sum(func.sum(Payslip.gross)),
                String,
            ).label("employer_cost"),
        )

    @staticmethod
    def _breakdown_stats():
        return (
            # prorated (paid) amounts; basic/housing/... hold the contractual rates
            cast(
                _coalesce_sum(func.sum(_prorated(PayslipSegment, "basic"))), String
            ).label("basic"),
            cast(
                _coalesce_sum(func.sum(_prorated(PayslipSegment, "housing"))), String
            ).label("housing"),
            cast(
                _coalesce_sum(func.sum(_prorated(PayslipSegment, "transport"))), String
            ).label("transport"),
            cast(
                _coalesce_sum(func.sum(_prorated(PayslipSegment, "other_allowance"))),
                String,
            ).label("other_allowance"),
        )

    @staticmethod
    def _one_off_breakdown_stats():
        return (
            cast(_coalesce_sum(func.sum(RunOneOffValue.bonus)), String).label("bonus"),
            cast(_coalesce_sum(func.sum(RunOneOffValue.reimbursement)), String).label(
                "reimbursement"
            ),
        )

    @staticmethod
    def _employment_period_start_date_trunc():
        return cast(func.date_trunc("month", EmploymentPeriod.start_date), Date).label(
            "start_date"
        )

    @staticmethod
    def _employment_period_end_date_trunc():
        return cast(func.date_trunc("month", EmploymentPeriod.end_date), Date).label(
            "end_date"
        )

    @staticmethod
    def _joiners_and_leavers_stats(joiners_and_leavers):
        return (
            func.count(joiners_and_leavers.c.start_date)
            .filter(joiners_and_leavers.c.start_date == joiners_and_leavers.c.month)
            .label("joiners"),
            func.count(joiners_and_leavers.c.end_date)
            .filter(joiners_and_leavers.c.end_date == joiners_and_leavers.c.month)
            .label("leavers"),
        )

    @staticmethod
    def _active_employees_stats(active_employees):
        return (
            func.count()
            .filter(
                or_(
                    active_employees.c.end_date.is_(None),
                    active_employees.c.end_date >= active_employees.c.last_day,
                )
            )
            .label("active_at_month_end"),
        )

    @staticmethod
    def _last_day(month):
        return cast(
            func.date_trunc("month", month)
            + text("interval '1 month'")
            - text("interval '1 day'"),
            Date,
        )

    def _headline_subquery(self, org_id: UUID):
        run_rank = (
            select(
                PayrollRun.id,
                func.row_number()
                .over(order_by=[PayrollRun.period.desc(), PayrollRun.id.desc()])
                .label("row_num"),
            )
            .where(PayrollRun.organization_id == org_id, self._valid_run())
            .cte("run_rank")
        )

        headline = (
            select(*self._headline_stats())
            .select_from(run_rank)
            .join(Payslip, run_rank.c.id == Payslip.payroll_run_id)
            .where(run_rank.c.row_num == 1)
            .subquery("headline")
        )

        return select(
            self._jsonb_select(_get_headline_json(headline))
        ).scalar_subquery()

    def _pending_work_subquery(self, org_id: UUID):
        open_runs = (
            select(func.count(PayrollRun.id))
            .where(
                PayrollRun.organization_id == org_id,
                PayrollRun.run_status.in_(
                    [PayrollRunStatus.DRAFT, PayrollRunStatus.IN_REVIEW]
                ),
            )
            .scalar_subquery()
        )

        active_invites = (
            select(func.count(Invite.id))
            .where(
                Invite.organization_id == org_id,
                Invite.expires_at > datetime.now(UTC),
                Invite.status == InviteStatus.ACTIVE,
            )
            .scalar_subquery()
        )

        pending_adjustments = (
            select(func.count(Adjustment.id))
            .where(
                Adjustment.organization_id == org_id,
                Adjustment.status == AdjustmentStatus.PENDING,
            )
            .scalar_subquery()
        )

        json_object = {
            "open_runs": open_runs,
            "active_invites": active_invites,
            "pending_adjustments": pending_adjustments,
        }

        return select(self._jsonb_select(json_object)).scalar_subquery()

    def _employee_activity_subquery(
        self, org_id: UUID, query_params: DashboardQueryParams
    ):
        series = self._get_month_series(query_params)
        month = cast(series.c.month, Date).label("month")

        start_date = self._employment_period_start_date_trunc()
        end_date = self._employment_period_end_date_trunc()

        joiners_and_leavers = (
            select(month, start_date, end_date)
            .select_from(series)
            .outerjoin(
                EmploymentPeriod,
                or_(start_date == month, end_date == month),
            )
            .where(
                or_(
                    EmploymentPeriod.organization_id.is_(None),
                    EmploymentPeriod.organization_id == org_id,
                )
            )
            .cte("activity")
        )

        last_day = func.least(func.current_date(), self._last_day(month)).label(
            "last_day"
        )

        active_employees = (
            select(month, last_day, end_date)
            .select_from(series)
            .outerjoin(EmploymentPeriod, start_date <= last_day)
            .where(
                or_(
                    EmploymentPeriod.organization_id.is_(None),
                    EmploymentPeriod.organization_id == org_id,
                )
            )
            .cte("active_employees")
        )

        joiners_and_leavers_stats = (
            select(
                joiners_and_leavers.c.month,
                *self._joiners_and_leavers_stats(joiners_and_leavers),
            )
            .group_by(joiners_and_leavers.c.month)
            .subquery("joiners_and_leavers_stats")
        )

        active_employees_stats = (
            select(
                active_employees.c.month,
                *self._active_employees_stats(active_employees),
            )
            .group_by(active_employees.c.month)
            .subquery("active_employees_stats")
        )

        json_object = {
            "month": joiners_and_leavers_stats.c.month,
            "joiners": joiners_and_leavers_stats.c.joiners,
            "leavers": joiners_and_leavers_stats.c.leavers,
            "active_at_month_end": active_employees_stats.c.active_at_month_end,
        }

        return (
            select(self._jsonb_select(json_object))
            .select_from(joiners_and_leavers_stats)
            .join(
                active_employees_stats,
                joiners_and_leavers_stats.c.month == active_employees_stats.c.month,
            )
            .scalar_subquery()
        )

    async def get_totals(self, org_id: UUID, query_params: DashboardQueryParams):
        """Headline, Employee activity and Pending work"""

        headline = self._headline_subquery(org_id)
        pending_work = self._pending_work_subquery(org_id)
        employee_activity = self._employee_activity_subquery(org_id, query_params)

        res = await self.async_session.execute(
            select(headline, pending_work, employee_activity)
        )
        return res.all()

    def _payslip_cost(self, run_id):
        breakdown = (
            select(*self._breakdown_stats())
            .select_from(Payslip)
            .join(PayslipSegment, PayslipSegment.payslip_id == Payslip.id)
            .where(Payslip.payroll_run_id == run_id)
            .subquery("breakdown")
        )

        return select(
            self._jsonb_select(_get_breakdown_json(breakdown))
        ).scalar_subquery()

    def _one_off_cost(self, run_id):
        breakdown = (
            select(*self._one_off_breakdown_stats())
            .where(RunOneOffValue.payroll_run_id == run_id)
            .subquery("one_off_breakdown")
        )

        return select(
            self._jsonb_select(_get_one_off_breakdown(breakdown))
        ).scalar_subquery()

    def _adjustment_cost(self, run_id):
        adjustments = (
            select(cast(_coalesce_sum(func.sum(Adjustment.amount)), String))
            .where(Adjustment.applied_in_run_id == run_id)
            .scalar_subquery()
        )

        return select(
            self._jsonb_select({"adjustments": adjustments})
        ).scalar_subquery()

    async def cost_breakdown(self, org_id: UUID):
        latest_run_id = (
            select(PayrollRun.id)
            .where(PayrollRun.organization_id == org_id, self._valid_run())
            .order_by(PayrollRun.period.desc(), PayrollRun.id.desc())
            .limit(1)
            .scalar_subquery()
        )

        payslip_cost = self._payslip_cost(latest_run_id)
        one_off_cost = self._one_off_cost(latest_run_id)
        adjustment_cost = self._adjustment_cost(latest_run_id)

        res = await self.async_session.execute(
            select(payslip_cost, one_off_cost, adjustment_cost)
        )
        return res.all()

    async def change(self, org_id: UUID):
        stmt = (
            select(PayrollRun.run_summary)
            .where(PayrollRun.organization_id == org_id, self._valid_run())
            .order_by(PayrollRun.period.desc(), PayrollRun.id.desc())
            .limit(2)
        )

        res = await self.async_session.execute(stmt)
        return res.scalars().all()

    def _trend_select(self, payslip_trend):
        valid_run = payslip_trend.c.run_status.in_(
            [PayrollRunStatus.APPROVED, PayrollRunStatus.PAID]
        )

        return (
            func.count(payslip_trend.c.id).filter(valid_run).label("total_payslips"),
            _coalesce_sum(func.sum(payslip_trend.c.gross).filter(valid_run)).label(
                "total_gross"
            ),
            _coalesce_sum(
                func.sum(payslip_trend.c.employee_pension).filter(valid_run)
            ).label("total_employee_pension"),
            _coalesce_sum(
                func.sum(payslip_trend.c.employer_pension).filter(valid_run)
            ).label("total_employer_pension"),
            _coalesce_sum(
                func.sum(payslip_trend.c.monthly_paye).filter(valid_run)
            ).label("total_paye"),
            _coalesce_sum(func.sum(payslip_trend.c.net_pay).filter(valid_run)).label(
                "total_net"
            ),
            (
                _coalesce_sum(
                    func.sum(payslip_trend.c.employer_pension).filter(valid_run)
                )
                + _coalesce_sum(func.sum(payslip_trend.c.gross).filter(valid_run))
            ).label("employer_cost"),
        )

    async def trend(self, org_id: UUID, query_params: DashboardQueryParams):
        series = self._get_month_series(query_params)
        month = cast(series.c.month, Date).label("month")

        payslip_trend = (
            select(month, PayrollRun.run_status, *PAYSLIP_SELECT)
            .select_from(series)
            .outerjoin(PayrollRun, PayrollRun.period == month)
            .outerjoin(Payslip, PayrollRun.id == Payslip.payroll_run_id)
            .where(
                or_(
                    PayrollRun.organization_id.is_(None),
                    PayrollRun.organization_id == org_id,
                )
            )
            .cte("payslip_trend")
        )

        res = await self.async_session.execute(
            select(payslip_trend.c.month, *self._trend_select(payslip_trend))
            .order_by(payslip_trend.c.month.asc())
            .group_by(payslip_trend.c.month)
        )
        return res.all()

    def _distribution_subquery(self, distribution_cte):
        pay_num = func.width_bucket(
            distribution_cte.c.net_pay, MIN_NET_WIDTH, MAX_NET_WIDTH, NUM_BUCKETS
        ).label("pay_num")

        net_pay = (
            select(pay_num, func.count(distribution_cte.c.id).label("net_pay_count"))
            .group_by(pay_num)
            .subquery("net_pay")
        )

        return select(
            self._jsonb_select(
                _get_distribution_json(net_pay.c.pay_num, net_pay.c.net_pay_count),
                sort_agg=True,
                sort_field=net_pay.c.pay_num.asc(),
            ).label("distribution"),
        ).scalar_subquery()

    # the sum and count, divided and rounded in python, keep the average exact
    def _total_net_pay_subquery(self, distribution_cte):
        return select(func.sum(distribution_cte.c.net_pay)).scalar_subquery()

    def _net_pay_count_subquery(self, distribution_cte):
        return select(func.count(distribution_cte.c.id)).scalar_subquery()

    # percentile_disc returns a real net pay, so numeric stays exact (cont works
    # in floats); ascending gives the lower middle value, descending the upper,
    # the same one for an odd count. The median is their average, in python
    def _lower_median_subquery(self, distribution_cte):
        return select(
            func.percentile_disc(0.5).within_group(distribution_cte.c.net_pay.asc())
        ).scalar_subquery()

    def _upper_median_subquery(self, distribution_cte):
        return select(
            func.percentile_disc(0.5).within_group(distribution_cte.c.net_pay.desc())
        ).scalar_subquery()

    async def net_pay_distribution(self, org_id: UUID):
        distribution_cte = (
            select(Payslip.id, Payslip.net_pay)
            .select_from(PayrollRun)
            .join(Payslip, PayrollRun.id == Payslip.payroll_run_id)
            .where(PayrollRun.organization_id == org_id, self._valid_run())
            .cte("distribution_cte")
        )

        lower_median_net_pay = self._lower_median_subquery(distribution_cte)
        upper_median_net_pay = self._upper_median_subquery(distribution_cte)
        total_net_pay = self._total_net_pay_subquery(distribution_cte)
        net_pay_count = self._net_pay_count_subquery(distribution_cte)
        distribution = self._distribution_subquery(distribution_cte)

        res = await self.async_session.execute(
            select(
                lower_median_net_pay.label("lower_median_net_pay"),
                upper_median_net_pay.label("upper_median_net_pay"),
                total_net_pay.label("total_net_pay"),
                net_pay_count.label("net_pay_count"),
                distribution.label("net_pay_distribution"),
            )
        )

        return res.all()
