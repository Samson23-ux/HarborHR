from datetime import UTC, datetime, timedelta
from itertools import chain
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import (
    Date,
    Integer,
    String,
    and_,
    cast,
    func,
    literal,
    or_,
    select,
    text,
    union_all,
)
from sqlalchemy.dialects.postgresql import JSONB, aggregate_order_by

from app.api.models.adjustment import Adjustment
from app.api.models.base import Base
from app.api.models.employee import EmploymentPeriod
from app.api.models.invite import Invite
from app.api.models.payroll_run import PayrollRun, RunOneOffValue
from app.api.models.payslip import Payslip
from app.api.repo.base import BaseRepository
from app.api.schemas.dashboard import DashboardQueryParams
from app.core.enum import AdjustmentStatus, InviteStatus, PayrollRunStatus

BUCKET_WIDTH = 100
NUM_BUCKETS = 10
MIN_NET_WIDTH = 0
MAX_NET_WIDTH = 1_000_000

def _prorated(prorated_pay, component: str):
    return func.coalesce(
        func.jsonb_extract_path_text(prorated_pay, component), "0.00"
    )


def _get_distribution_json(pay_num, pay_num_count):
    return {
        "lower_bound": (pay_num - 1) * BUCKET_WIDTH * 1000,
        "upper_bound": pay_num * BUCKET_WIDTH * 1000 - 1,
        "employee_count": pay_num_count,
    }


def _get_totals_json(
    headline, open_runs, active_invites, pending_adjustments, activity
):
    return {
        "headline": headline,
        "open_runs": open_runs,
        "active_invites": active_invites,
        "pending_adjustments": pending_adjustments,
        "month": activity.c.month,
        "joiners": activity.c.joiners,
        "leavers": activity.c.leavers,
        "active_at_month_end": activity.c.active_at_month_end,
    }


def _get_breakdown_json(payslip_cost, one_off_cost, adjustment_cost):
    return {
        "basic": payslip_cost.c.basic,
        "housing": payslip_cost.c.housing,
        "transport": payslip_cost.c.transport,
        "other_allowance": payslip_cost.c.other_allowance,
        "bonus": one_off_cost.c.bonus,
        "reimbursement": one_off_cost.c.reimbursement,
        "adjustments": adjustment_cost,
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

    def _latest_run_id(self, org_id: UUID):
        # the latest finalised run, which the headline, cost breakdown and net pay
        # distribution all report on
        return (
            select(PayrollRun.id)
            .where(PayrollRun.organization_id == org_id, self._valid_run())
            .order_by(PayrollRun.period.desc(), PayrollRun.id.desc())
            .limit(1)
            .scalar_subquery()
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
    def _breakdown_stats(prorated_pay):
        # the run's prorated (paid) amounts, already summed by the worker; 0.00 for
        # a run calculated before they were stored
        return (
            _prorated(prorated_pay, "basic").label("basic"),
            _prorated(prorated_pay, "housing").label("housing"),
            _prorated(prorated_pay, "transport").label("transport"),
            _prorated(prorated_pay, "other_allowance").label("other_allowance"),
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
    def _month_trunc(column):
        return cast(func.date_trunc("month", column), Date)

    def _activity_events(self, org_id: UUID):
        """One row per event, bucketed by month: a joiner, a leaver, and the +1/-1
        each period adds to the active count. Every bucket is capped at today, so
        the current month only counts what has happened so far"""
        start_date = EmploymentPeriod.start_date
        end_date = EmploymentPeriod.end_date
        # the first day a leaver no longer counts as active: someone whose last day
        # is the month's last day is still active at that month's end
        inactive_from = end_date + 1

        joined = select(
            self._month_trunc(start_date).label("month"),
            literal(1).label("joiners"),
            literal(0).label("leavers"),
            literal(1).label("change"),
        ).where(
            EmploymentPeriod.organization_id == org_id,
            start_date <= func.current_date(),
        )

        left = select(
            self._month_trunc(end_date).label("month"),
            literal(0).label("joiners"),
            literal(1).label("leavers"),
            literal(0).label("change"),
        ).where(
            EmploymentPeriod.organization_id == org_id,
            end_date <= func.current_date(),
        )

        inactive = select(
            self._month_trunc(inactive_from).label("month"),
            literal(0).label("joiners"),
            literal(0).label("leavers"),
            literal(-1).label("change"),
        ).where(
            EmploymentPeriod.organization_id == org_id,
            inactive_from <= func.current_date(),
        )

        return union_all(joined, left, inactive).subquery("activity_events")

    @staticmethod
    def _active_before(org_id: UUID, query_params: DashboardQueryParams):
        # active at the end of the month before the range: the running total's start
        before = query_params.from_date.replace(day=1) - timedelta(days=1)

        return (
            select(func.count(EmploymentPeriod.id))
            .where(
                EmploymentPeriod.organization_id == org_id,
                EmploymentPeriod.start_date <= before,
                or_(
                    EmploymentPeriod.end_date.is_(None),
                    EmploymentPeriod.end_date >= before,
                ),
            )
            .scalar_subquery()
        )

    def _headline_subquery(self, org_id: UUID):
        # the latest finalised run's summary; NULL for an org without one
        return (
            select(PayrollRun.run_summary)
            .where(PayrollRun.id == self._latest_run_id(org_id))
            .scalar_subquery()
        )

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

        return open_runs, active_invites, pending_adjustments

    def _employee_activity_subquery(
        self, org_id: UUID, query_params: DashboardQueryParams
    ):
        """Joiners, leavers and the active count per month. Rather than pairing every
        month with every employment period, each period adds +1 when it starts and
        -1 once inactive, and a running total over the months gives the count"""
        series = self._get_month_series(query_params)
        month = cast(series.c.month, Date).label("month")

        events = self._activity_events(org_id)
        monthly = (
            select(
                events.c.month,
                func.sum(events.c.joiners).label("joiners"),
                func.sum(events.c.leavers).label("leavers"),
                func.sum(events.c.change).label("change"),
            )
            .group_by(events.c.month)
            .subquery("monthly_activity")
        )

        # months without events have no row; they keep the running total
        running_change = func.sum(_coalesce_sum(monthly.c.change)).over(
            order_by=month
        )

        activity_stats = (
            select(
                month,
                cast(_coalesce_sum(monthly.c.joiners), Integer).label("joiners"),
                cast(_coalesce_sum(monthly.c.leavers), Integer).label("leavers"),
                cast(
                    self._active_before(org_id, query_params) + running_change, Integer
                ).label("active_at_month_end"),
            )
            .select_from(series)
            .outerjoin(monthly, monthly.c.month == month)
            .subquery("activity_stats")
        )

        return activity_stats

    async def get_totals(self, org_id: UUID, query_params: DashboardQueryParams):
        """Headline, Employee activity and Pending work"""

        headline = self._headline_subquery(org_id)
        activity = self._employee_activity_subquery(org_id, query_params)
        open_runs, active_invites, pending_adjustments = self._pending_work_subquery(
            org_id
        )

        res = await self.async_session.execute(
            select(
                self._jsonb_select(
                    _get_totals_json(
                        headline,
                        open_runs,
                        active_invites,
                        pending_adjustments,
                        activity,
                    )
                )
            )
        )
        return res.scalar()

    def _payslip_cost(self, run_id):
        # no row without a finalised run; the service falls back to zeros
        return (
            select(*self._breakdown_stats(PayrollRun.prorated_pay))
            .where(PayrollRun.id == run_id)
            .subquery("payslip_cost_cost")
        )

    def _one_off_cost(self, run_id):
        return (
            select(*self._one_off_breakdown_stats())
            .where(RunOneOffValue.payroll_run_id == run_id)
            .subquery("one_off_cost")
        )

    def _adjustment_cost(self, run_id):
        return (
            select(cast(_coalesce_sum(func.sum(Adjustment.amount)), String))
            .where(Adjustment.applied_in_run_id == run_id)
            .scalar_subquery()
        )

    async def cost_breakdown(self, org_id: UUID):
        latest_run_id = self._latest_run_id(org_id)

        payslip_cost = self._payslip_cost(latest_run_id)
        one_off_cost = self._one_off_cost(latest_run_id)
        adjustment_cost = self._adjustment_cost(latest_run_id)

        jsonb_object = _get_breakdown_json(payslip_cost, one_off_cost, adjustment_cost)

        res = await self.async_session.execute(select(self._jsonb_select(jsonb_object)))
        return res.scalar()

    async def change(self, org_id: UUID):
        stmt = (
            select(PayrollRun.run_summary)
            .where(PayrollRun.organization_id == org_id, self._valid_run())
            .order_by(PayrollRun.period.desc(), PayrollRun.id.desc())
            .limit(2)
        )

        res = await self.async_session.execute(stmt)
        return res.scalars().all()

    async def trend(self, org_id: UUID, query_params: DashboardQueryParams):
        series = self._get_month_series(query_params)
        month = cast(series.c.month, Date).label("month")

        # at most one finalised run per month (idx_payroll_run_period), so each
        # month is its run's summary, or NULL without one
        res = await self.async_session.execute(
            select(month, PayrollRun.run_summary)
            .select_from(series)
            .outerjoin(
                PayrollRun,
                and_(
                    PayrollRun.period == month,
                    PayrollRun.organization_id == org_id,
                    self._valid_run(),
                ),
            )
            .order_by(month.asc())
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
        return select(
            _coalesce_sum(func.sum(distribution_cte.c.net_pay))
        ).scalar_subquery()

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
            .where(Payslip.payroll_run_id == self._latest_run_id(org_id))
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
