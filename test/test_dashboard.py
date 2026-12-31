import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import uuid4, uuid7
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.models.payroll_run import PayrollRun
from app.api.models.payslip import Payslip, PayslipSegment
from app.api.services.dashboard import EMPTY_NET_PAY_BANDS, DashBoardService
from app.core.config import get_settings
from app.core.enum import ComputationStatus, ErrorCode, PayrollRunStatus
from app.deps import get_dashboard_service
from app.main import app
from test.conftest import (
    _login_user,
    add_employee_to_db,
    add_employment_period_to_db,
    add_pay_to_db,
    add_statutory_rule_to_db,
    add_user,
)

SETTINGS = get_settings()
TODAY = datetime.now(ZoneInfo(SETTINGS.DEFAULT_TIMEZONE)).date()


def _run_period(days_back: int = 0) -> date:
    """Runs are monthly: the first of the month, `days_back` days ago rounded up
    to whole months, so 0 is this month and 1, 31 or 32 the month before"""
    months_back = -(-days_back // 31)
    year, month = divmod(TODAY.year * 12 + TODAY.month - 1 - months_back, 12)
    return date(year, month + 1, 1)


THIS_MONTH = _run_period()
LAST_MONTH = _run_period(31)
# a rule dated the day before last month starts is in force for both runs
RULE_EFFECTIVE_FROM = LAST_MONTH - timedelta(days=1)

# last month to today: two months in the series
DASHBOARD_PARAMS = {"from": LAST_MONTH.isoformat(), "to": TODAY.isoformat()}


class _OneSessionAtATime:
    """The dashboard opens a session per query to run them concurrently. In
    tests every session shares the fixture's single connection (rolled back
    after each test), which cannot run two queries at once, so sessions are
    handed out one at a time"""

    def __init__(self, session_maker: async_sessionmaker):
        self._session_maker = session_maker
        self._lock = asyncio.Lock()

    @asynccontextmanager
    async def _session(self):
        async with self._lock, self._session_maker() as session:
            yield session

    def __call__(self):
        return self._session()


@pytest.fixture
def dashboard_service(async_client: httpx.AsyncClient, session_maker):
    # the real service builds sessions from the app's own factory, which the
    # get_session override does not reach; point it at the test database
    app.dependency_overrides[get_dashboard_service] = lambda: DashBoardService(
        session_maker=_OneSessionAtATime(session_maker)
    )
    yield
    app.dependency_overrides.pop(get_dashboard_service, None)


def _summary(*payslips: dict) -> dict:
    return {
        "total_payslips": len(payslips),
        "total_gross": str(sum(p["gross"] for p in payslips)),
        "total_employee_pension": str(sum(p["employee_pension"] for p in payslips)),
        "total_employer_pension": str(sum(p["employer_pension"] for p in payslips)),
        "total_paye": str(sum(p["monthly_paye"] for p in payslips)),
        "total_deductions": str(
            sum(p["employee_pension"] + p["monthly_paye"] for p in payslips)
        ),
        "total_net": str(sum(p["net_pay"] for p in payslips)),
    }


def _prorated_pay(*paid: dict) -> dict:
    """The run's prorated pay, as the worker stores it: summed per component"""
    return {
        component: str(sum(p[component] for p in paid))
        for component in ("basic", "housing", "transport", "other_allowance")
    }


async def _add_run_to_db(
    session_maker: async_sessionmaker, user: dict, **overrides
) -> dict:
    rule = await add_statutory_rule_to_db(
        session_maker,
        user["id"],
        RULE_EFFECTIVE_FROM,
        version=int(uuid4().int % 1_000_000) + 1,
    )
    run = {
        "id": uuid7(),
        "organization_id": user["organization_id"],
        "period": THIS_MONTH,
        "statutory_rule_id": rule["id"],
        "run_status": PayrollRunStatus.APPROVED,
        "computation_status": ComputationStatus.CALCULATED,
        "started_at": datetime.now(UTC),
        "last_enqueued_at": datetime.now(UTC),
    }
    run.update(overrides)

    async with session_maker() as session:
        session.add(PayrollRun(**run))
        await session.commit()

    return run


async def _add_payslip_to_db(
    session_maker: async_sessionmaker,
    run: dict,
    employee: dict,
    pay: dict,
    *,
    paid: dict[str, Decimal],
    employee_pension: Decimal,
    employer_pension: Decimal,
    monthly_paye: Decimal,
) -> dict:
    """One full-month segment; `paid` is the prorated pay per component"""
    gross = sum(paid.values())
    payslip = {
        "id": uuid7(),
        "organization_id": run["organization_id"],
        "payroll_run_id": run["id"],
        "employee_id": employee["id"],
        "gross": gross,
        "pensionable_pay": paid["basic"] + paid["housing"] + paid["transport"],
        "employee_pension": employee_pension,
        "employer_pension": employer_pension,
        "monthly_paye": monthly_paye,
        "net_pay": gross - employee_pension - monthly_paye,
    }
    segment = {
        "id": uuid7(),
        "organization_id": run["organization_id"],
        "payslip_id": payslip["id"],
        "segment_num": 1,
        "employee_pay_id": pay["id"],
        "days_paid": 30,
        **paid,
        "prorated_pay": {component: str(v) for component, v in paid.items()},
        "gross": gross,
        "pensionable_pay": payslip["pensionable_pay"],
        "annual_gross": gross * 12,
        "relief": Decimal("200000.00"),
        "annual_taxable_without_one_off": Decimal("0.00"),
        "annual_tax": Decimal("0.00"),
        "monthly_paye": monthly_paye,
    }

    async with session_maker() as session:
        session.add(Payslip(**payslip))
        await session.flush()
        session.add(PayslipSegment(**segment))
        await session.commit()

    return payslip


async def _admin(session_maker: async_sessionmaker) -> dict:
    return await add_user(
        uuid7(),
        session_maker,
        role_key="admin",
        email=f"admin_{uuid4().hex[:8]}@example.com",
    )


async def _employee(session_maker: async_sessionmaker, user: dict) -> tuple:
    """An employee who joined at the start of this month, with a pay record"""
    employee = await add_employee_to_db(session_maker, user["organization_id"])
    await add_employment_period_to_db(session_maker, employee, THIS_MONTH)
    pay = await add_pay_to_db(session_maker, employee, user["id"], THIS_MONTH)
    return employee, pay


AYO_PAID = {
    "basic": Decimal("300000.00"),
    "housing": Decimal("150000.00"),
    "transport": Decimal("50000.00"),
    "other_allowance": Decimal("0.00"),
}
BISI_PAID = {
    "basic": Decimal("250000.00"),
    "housing": Decimal("100000.00"),
    "transport": Decimal("50000.00"),
    "other_allowance": Decimal("0.00"),
}


async def _arrange_finalised_run(session_maker: async_sessionmaker) -> tuple:
    """This month: an approved run for two employees. Last month: a draft run,
    which must not count as payroll but does count as open work"""
    user = await _admin(session_maker)
    ayo, ayo_pay = await _employee(session_maker, user)
    bisi, bisi_pay = await _employee(session_maker, user)

    run = await _add_run_to_db(session_maker, user)
    ayo_slip = await _add_payslip_to_db(
        session_maker,
        run,
        ayo,
        ayo_pay,
        paid=AYO_PAID,
        employee_pension=Decimal("40000.00"),
        employer_pension=Decimal("50000.00"),
        monthly_paye=Decimal("66066.67"),
    )
    bisi_slip = await _add_payslip_to_db(
        session_maker,
        run,
        bisi,
        bisi_pay,
        paid=BISI_PAID,
        employee_pension=Decimal("32000.00"),
        employer_pension=Decimal("40000.00"),
        monthly_paye=Decimal("50000.00"),
    )
    async with session_maker() as session:
        stored = await session.get(PayrollRun, run["id"])
        stored.run_summary = _summary(ayo_slip, bisi_slip)
        stored.prorated_pay = _prorated_pay(AYO_PAID, BISI_PAID)
        await session.commit()

    draft = await _add_run_to_db(
        session_maker, user, period=LAST_MONTH, run_status=PayrollRunStatus.DRAFT
    )
    await _add_payslip_to_db(
        session_maker,
        draft,
        ayo,
        ayo_pay,
        paid=AYO_PAID,
        employee_pension=Decimal("40000.00"),
        employer_pension=Decimal("50000.00"),
        monthly_paye=Decimal("66066.67"),
    )

    return user, (ayo_slip, bisi_slip)


class TestDashboardAccess:
    @pytest.mark.asyncio
    async def test_forbidden_for_employee_role(
        self, async_client: httpx.AsyncClient, session_maker, dashboard_service
    ):
        user = await add_user(
            uuid7(),
            session_maker,
            role_key="employee",
            email=f"employee_{uuid4().hex[:8]}@example.com",
        )

        res = await async_client.get(
            "/dashboard",
            params=DASHBOARD_PARAMS,
            headers=await _login_user(async_client, user),
        )

        assert res.status_code == 403
        assert res.json()["error"]["code"] == ErrorCode.NOT_PERMITTED

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "params",
        [
            # from after to
            {"from": TODAY.isoformat(), "to": LAST_MONTH.isoformat()},
            # to in the future
            {
                "from": LAST_MONTH.isoformat(),
                "to": (TODAY + timedelta(days=1)).isoformat(),
            },
        ],
    )
    async def test_rejects_invalid_date_range(
        self,
        async_client: httpx.AsyncClient,
        session_maker,
        dashboard_service,
        params,
    ):
        user = await _admin(session_maker)

        res = await async_client.get(
            "/dashboard",
            params=params,
            headers=await _login_user(async_client, user),
        )

        assert res.status_code == 422
        assert res.json()["error"]["code"] == ErrorCode.VALIDATION_ERROR


class TestDashboard:
    @pytest.mark.asyncio
    async def test_reports_the_latest_finalised_run(
        self, async_client: httpx.AsyncClient, session_maker, dashboard_service
    ):
        user, _ = await _arrange_finalised_run(session_maker)

        res = await async_client.get(
            "/dashboard",
            params=DASHBOARD_PARAMS,
            headers=await _login_user(async_client, user),
        )

        assert res.status_code == 200
        data = res.json()["data"]

        assert data["headline"] == {
            "total_payslips": 2,
            "total_gross": "900000.00",
            "total_employee_pension": "72000.00",
            "total_employer_pension": "90000.00",
            "total_paye": "116066.67",
            "total_net": "711933.33",
            "employer_cost": "990000.00",
        }

        # prorated pay per component, which adds up to gross
        cost = data["cost_breakdown"]
        assert Decimal(cost["basic"]) == Decimal("550000.00")
        assert Decimal(cost["housing"]) == Decimal("250000.00")
        assert Decimal(cost["transport"]) == Decimal("100000.00")
        assert Decimal(cost["other_allowance"]) == Decimal("0.00")
        assert Decimal(cost["employer_pension"]) == Decimal("90000.00")

        # the draft run last month is not payroll: no run that month
        trend = {t["month"]: t for t in data["payroll_trend"]}
        assert trend[LAST_MONTH.isoformat()]["has_run"] is False
        assert trend[LAST_MONTH.isoformat()]["total_payslips"] == 0
        assert trend[THIS_MONTH.isoformat()]["has_run"] is True
        assert trend[THIS_MONTH.isoformat()]["total_payslips"] == 2

        # only the approved run's two payslips
        distribution = data["net_pay_distribution"]
        assert sum(b["employee_count"] for b in distribution["pay_bands"]) == 2
        # (433,933.33 + 278,000.00) / 2 = 355,966.665, rounded half even; with
        # two payslips the median is the same average of the middle values
        assert Decimal(distribution["average_net"]) == Decimal("355966.66")
        assert Decimal(distribution["median_net"]) == Decimal("355966.66")

        assert data["employee_activity"][THIS_MONTH.isoformat()] == {
            "month": THIS_MONTH.isoformat(),
            "joiners": 2,
            "leavers": 0,
            "active_at_month_end": 2,
        }

        assert data["pending_work"] == {
            "open_runs": 1,
            "active_invites": 0,
            "pending_adjustments": 0,
        }

        # no earlier finalised run: the change is the whole amount, at 0%
        assert data["payroll_change"]["total_gross"] == {
            "change": "900000.00",
            "change_percent": "0.00",
        }

    @pytest.mark.asyncio
    async def test_ignores_earlier_finalised_runs(
        self, async_client: httpx.AsyncClient, session_maker, dashboard_service
    ):
        user, _ = await _arrange_finalised_run(session_maker)
        # an approved run two months ago, for one employee
        chidi, chidi_pay = await _employee(session_maker, user)
        earlier = await _add_run_to_db(session_maker, user, period=_run_period(62))
        chidi_slip = await _add_payslip_to_db(
            session_maker,
            earlier,
            chidi,
            chidi_pay,
            paid=BISI_PAID,
            employee_pension=Decimal("32000.00"),
            employer_pension=Decimal("40000.00"),
            monthly_paye=Decimal("50000.00"),
        )
        async with session_maker() as session:
            stored = await session.get(PayrollRun, earlier["id"])
            stored.run_summary = _summary(chidi_slip)
            stored.prorated_pay = _prorated_pay(BISI_PAID)
            await session.commit()

        res = await async_client.get(
            "/dashboard",
            params=DASHBOARD_PARAMS,
            headers=await _login_user(async_client, user),
        )

        assert res.status_code == 200
        data = res.json()["data"]

        # the headline, cost breakdown and distribution cover this month's run
        assert data["headline"]["total_payslips"] == 2
        assert data["headline"]["total_gross"] == "900000.00"
        assert Decimal(data["cost_breakdown"]["basic"]) == Decimal("550000.00")
        distribution = data["net_pay_distribution"]
        assert sum(b["employee_count"] for b in distribution["pay_bands"]) == 2
        assert Decimal(distribution["average_net"]) == Decimal("355966.66")

        # the earlier run is what the change compares against: 900,000 vs 400,000
        assert data["payroll_change"]["total_gross"] == {
            "change": "500000.00",
            "change_percent": "125.00",
        }

    @pytest.mark.asyncio
    async def test_excludes_other_organizations(
        self, async_client: httpx.AsyncClient, session_maker, dashboard_service
    ):
        user, _ = await _arrange_finalised_run(session_maker)
        # another org's approved run this month
        await _arrange_finalised_run(session_maker)

        res = await async_client.get(
            "/dashboard",
            params=DASHBOARD_PARAMS,
            headers=await _login_user(async_client, user),
        )

        assert res.status_code == 200
        data = res.json()["data"]
        assert data["headline"]["total_payslips"] == 2
        assert data["headline"]["total_gross"] == "900000.00"
        assert data["pending_work"]["open_runs"] == 1

    @pytest.mark.asyncio
    async def test_new_organization_without_runs(
        self, async_client: httpx.AsyncClient, session_maker, dashboard_service
    ):
        user = await _admin(session_maker)

        res = await async_client.get(
            "/dashboard",
            params=DASHBOARD_PARAMS,
            headers=await _login_user(async_client, user),
        )

        assert res.status_code == 200
        data = res.json()["data"]
        assert data["headline"]["total_payslips"] == 0
        assert all(t["has_run"] is False for t in data["payroll_trend"])
        # every band, with no employees in any
        pay_bands = data["net_pay_distribution"]["pay_bands"]
        assert len(pay_bands) == len(EMPTY_NET_PAY_BANDS)
        assert all(band["employee_count"] == 0 for band in pay_bands)
        # no run to break down: every component is zero
        assert all(Decimal(v) == 0 for v in data["cost_breakdown"].values())
        # a month with no employment periods still gets a row, counted as zero
        assert all(
            (a["joiners"], a["leavers"], a["active_at_month_end"]) == (0, 0, 0)
            for a in data["employee_activity"].values()
        )


class TestEmployeeActivity:
    async def _activity(
        self, async_client: httpx.AsyncClient, user: dict, month: date
    ) -> dict:
        res = await async_client.get(
            "/dashboard",
            params=DASHBOARD_PARAMS,
            headers=await _login_user(async_client, user),
        )
        assert res.status_code == 200
        return res.json()["data"]["employee_activity"][month.isoformat()]

    @pytest.mark.asyncio
    async def test_leaver_on_the_last_day_is_active_at_month_end(
        self, async_client: httpx.AsyncClient, session_maker, dashboard_service
    ):
        user = await _admin(session_maker)
        employee = await add_employee_to_db(session_maker, user["organization_id"])
        await add_employment_period_to_db(
            session_maker,
            employee,
            LAST_MONTH + timedelta(days=9),
            THIS_MONTH - timedelta(days=1),
        )

        assert await self._activity(async_client, user, LAST_MONTH) == {
            "month": LAST_MONTH.isoformat(),
            "joiners": 1,
            "leavers": 1,
            "active_at_month_end": 1,
        }

    @pytest.mark.asyncio
    async def test_current_month_counts_as_of_today(
        self, async_client: httpx.AsyncClient, session_maker, dashboard_service
    ):
        tomorrow = TODAY + timedelta(days=1)
        if tomorrow.month != TODAY.month:
            pytest.skip("needs a later day in the current month")

        user = await _admin(session_maker)
        # still employed today, leaving later this month
        leaving = await add_employee_to_db(session_maker, user["organization_id"])
        await add_employment_period_to_db(session_maker, leaving, THIS_MONTH, tomorrow)
        # joins later this month: not active yet
        starting = await add_employee_to_db(session_maker, user["organization_id"])
        await add_employment_period_to_db(session_maker, starting, tomorrow)

        # as of today: neither the start nor the leave has happened yet
        assert await self._activity(async_client, user, THIS_MONTH) == {
            "month": THIS_MONTH.isoformat(),
            "joiners": 1,
            "leavers": 0,
            "active_at_month_end": 1,
        }
