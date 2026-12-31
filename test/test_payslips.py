from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import uuid4, uuid7
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.models.payroll_run import PayrollRun
from app.api.models.payslip import Payslip, PayslipSegment
from app.api.models.user import User
from app.core.config import get_settings
from app.core.enum import ComputationStatus, PayrollRunStatus
from test.conftest import (
    _login_user,
    add_employee_to_db,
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


# a rule dated the day before this month starts is in force for this month's run
RULE_EFFECTIVE_FROM = _run_period() - timedelta(days=1)



async def _add_run_to_db(
    session_maker: async_sessionmaker,
    user: dict,
    **overrides,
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
        "period": _run_period(),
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
    pay: dict | None = None,
    *,
    segments: int = 0,
    **overrides,
) -> tuple[dict, list[dict]]:
    payslip = {
        "id": uuid7(),
        "organization_id": run["organization_id"],
        "payroll_run_id": run["id"],
        "employee_id": employee["id"],
        "gross": Decimal("1150.00"),
        "pensionable_pay": Decimal("1100.00"),
        "employee_pension": Decimal("88.00"),
        "employer_pension": Decimal("110.00"),
        "monthly_paye": Decimal("100.00"),
        "net_pay": Decimal("962.00"),
    }
    payslip.update(overrides)

    segment_rows = []
    for segment_num in range(1, segments + 1):
        segment_rows.append(
            {
                "id": uuid7(),
                "organization_id": run["organization_id"],
                "payslip_id": payslip["id"],
                "segment_num": segment_num,
                "employee_pay_id": pay["id"],
                "days_paid": 30,
                "basic": Decimal("1000.00"),
                "housing": Decimal("100.00"),
                "transport": Decimal("50.00"),
                "other_allowance": Decimal("0.00"),
                "prorated_pay": {
                    "basic": "1000.00",
                    "housing": "100.00",
                    "transport": "50.00",
                    "other_allowance": "0.00",
                },
                "gross": Decimal("1150.00"),
                "pensionable_pay": Decimal("1100.00"),
                "annual_gross": Decimal("13800.00"),
                "relief": Decimal("200000.00"),
                "annual_taxable_without_one_off": Decimal("0.00"),
                "annual_tax": Decimal("0.00"),
                "monthly_paye": Decimal("100.00"),
            }
        )

    async with session_maker() as session:
        session.add(Payslip(**payslip))
        await session.flush()
        for segment in segment_rows:
            session.add(PayslipSegment(**segment))
        await session.commit()

    return payslip, segment_rows


async def _link_user_to_employee(
    session_maker: async_sessionmaker, user: dict, employee: dict
) -> None:
    async with session_maker() as session:
        await session.execute(
            update(User)
            .where(User.id == user["id"])
            .values(employee_id=employee["id"])
        )
        await session.commit()


async def _arrange(
    session_maker: async_sessionmaker,
    *,
    link_user: bool = True,
    role_key: str = "employee",
    run_status: PayrollRunStatus = PayrollRunStatus.APPROVED,
) -> tuple[dict, dict, dict, dict]:
    user = await add_user(
        uuid7(),
        session_maker,
        role_key=role_key,
        email=f"{role_key}_{uuid4().hex[:8]}@example.com",
    )
    employee = await add_employee_to_db(session_maker, user["organization_id"])
    pay = await add_pay_to_db(
        session_maker,
        employee,
        user["id"],
        TODAY - timedelta(days=1),
    )
    run = await _add_run_to_db(session_maker, user, run_status=run_status)

    if link_user:
        await _link_user_to_employee(session_maker, user, employee)

    return user, employee, run, pay


class TestGetOwnPayslips:
    @pytest.mark.asyncio
    async def test_lists_own_finalized_payslips_with_segments(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
    ):
        user, employee, approved_run, pay = await _arrange(session_maker)
        approved, _ = await _add_payslip_to_db(
            session_maker, approved_run, employee, pay, segments=2
        )

        paid_run = await _add_run_to_db(
            session_maker,
            user,
            period=_run_period(31),
            run_status=PayrollRunStatus.PAID,
        )
        paid, _ = await _add_payslip_to_db(session_maker, paid_run, employee, pay, segments=1)

        draft_run = await _add_run_to_db(
            session_maker,
            user,
            period=_run_period(62),
            run_status=PayrollRunStatus.DRAFT,
        )
        await _add_payslip_to_db(session_maker, draft_run, employee, pay)

        other_employee = await add_employee_to_db(
            session_maker, user["organization_id"]
        )
        await _add_payslip_to_db(session_maker, approved_run, other_employee, pay)

        res = await async_client.get(
            "/payslips", headers=await _login_user(async_client, user)
        )

        assert res.status_code == 200
        data = res.json()["data"]
        assert {p["id"] for p in data} == {str(approved["id"]), str(paid["id"])}

        approved_res = next(p for p in data if p["id"] == str(approved["id"]))
        assert [s["segment_num"] for s in approved_res["segments"]] == [1, 2]

        paid_res = next(p for p in data if p["id"] == str(paid["id"]))
        assert [s["segment_num"] for s in paid_res["segments"]] == [1]

    @pytest.mark.asyncio
    async def test_returns_404_when_only_draft_payslips_exist(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
    ):
        user, employee, run, pay = await _arrange(
            session_maker, run_status=PayrollRunStatus.DRAFT
        )
        await _add_payslip_to_db(session_maker, run, employee, pay)

        res = await async_client.get(
            "/payslips", headers=await _login_user(async_client, user)
        )

        assert res.status_code == 404

    @pytest.mark.asyncio
    async def test_returns_404_when_user_not_linked_to_employee(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
    ):
        user, employee, run, pay = await _arrange(session_maker, link_user=False)
        await _add_payslip_to_db(session_maker, run, employee, pay)

        res = await async_client.get(
            "/payslips", headers=await _login_user(async_client, user)
        )

        assert res.status_code == 404

    @pytest.mark.asyncio
    async def test_forbidden_for_non_employee_roles(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
    ):
        user, _, _, _ = await _arrange(session_maker, role_key="admin")

        res = await async_client.get(
            "/payslips", headers=await _login_user(async_client, user)
        )

        assert res.status_code == 403

    @pytest.mark.asyncio
    async def test_paginates_with_cursor(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
    ):
        user, employee, _, pay = await _arrange(session_maker)
        created_ids = set()
        for offset in (1, 32, 63):
            run = await _add_run_to_db(
                session_maker,
                user,
                period=_run_period(offset),
                run_status=PayrollRunStatus.PAID,
            )
            payslip, _ = await _add_payslip_to_db(session_maker, run, employee, pay)
            created_ids.add(str(payslip["id"]))

        headers = await _login_user(async_client, user)

        first = await async_client.get("/payslips?limit=2", headers=headers)
        assert first.status_code == 200
        first_body = first.json()
        first_ids = {p["id"] for p in first_body["data"]}
        assert len(first_ids) == 2
        assert first_body["cursor"]

        second = await async_client.get(
            f"/payslips?limit=2&cursor={first_body['cursor']}", headers=headers
        )
        assert second.status_code == 200
        second_ids = {p["id"] for p in second.json()["data"]}
        assert len(second_ids) == 1
        assert first_ids | second_ids == created_ids


class TestGetOwnPayslip:
    @pytest.mark.asyncio
    async def test_get_returns_payslip_with_segments(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
    ):
        user, employee, run, pay = await _arrange(session_maker)
        payslip, _ = await _add_payslip_to_db(
            session_maker, run, employee, pay, segments=2
        )

        res = await async_client.get(
            f"/payslips/{payslip['id']}",
            headers=await _login_user(async_client, user),
        )

        assert res.status_code == 200
        data = res.json()["data"]
        assert data["id"] == str(payslip["id"])
        assert [s["segment_num"] for s in data["segments"]] == [1, 2]

    @pytest.mark.asyncio
    async def test_get_returns_line_items_that_reconcile(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
    ):
        """Every category, adjustments on their own lines; the items add up to the
        stored gross and net without the client calculating anything"""
        user, employee, run, pay = await _arrange(session_maker)
        # 1,150 paid + 50 basic increment - 20 housing decrement + 200 bonus
        payslip, _ = await _add_payslip_to_db(
            session_maker,
            run,
            employee,
            pay,
            segments=1,
            gross=Decimal("1380.00"),
            bonus=Decimal("200.00"),
            reimbursement=Decimal("100.00"),
            other_deduction=Decimal("10.00"),
            adjustments_total=Decimal("60.00"),
            adjustments=[
                {"component_type": "basic", "adjustment_type": "increment", "amount": "50.00"},
                {"component_type": "housing", "adjustment_type": "decrement", "amount": "20.00"},
                {"component_type": "reimbursement", "adjustment_type": "increment", "amount": "30.00"},
            ],
            # 1,380 + 100 + 30 reimbursed - 88 pension - 100 PAYE - 10 other
            net_pay=Decimal("1312.00"),
        )

        res = await async_client.get(
            f"/payslips/{payslip['id']}",
            headers=await _login_user(async_client, user),
        )

        assert res.status_code == 200
        items = res.json()["data"]["line_items"]
        assert [(i["code"], i["category"], i["amount"]) for i in items] == [
            ("basic", "earning", "1000.00"),
            ("housing", "earning", "100.00"),
            ("transport", "earning", "50.00"),
            ("other_allowance", "earning", "0.00"),
            ("bonus", "earning", "200.00"),
            ("basic_adjustment", "earning", "50.00"),
            ("housing_adjustment", "earning", "-20.00"),
            ("reimbursement_adjustment", "earning", "30.00"),
            ("reimbursement", "earning", "100.00"),
            ("employee_pension", "deduction", "88.00"),
            ("paye", "deduction", "100.00"),
            ("other_deduction", "deduction", "10.00"),
            ("employer_pension", "employer_contribution", "110.00"),
        ]
        assert items[0]["label"] == "Basic" and items[10]["label"] == "PAYE"

        def total(category, exclude=()):
            return sum(
                Decimal(i["amount"])
                for i in items
                if i["category"] == category and i["code"] not in exclude
            )

        reimbursed = ("reimbursement", "reimbursement_adjustment")
        assert total("earning", exclude=reimbursed) == Decimal("1380.00")
        assert total("earning") - total("deduction") == Decimal("1312.00")

    @pytest.mark.asyncio
    async def test_get_hides_payslip_from_non_final_run(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
    ):
        user, employee, run, pay = await _arrange(
            session_maker, run_status=PayrollRunStatus.DRAFT
        )
        payslip, _ = await _add_payslip_to_db(session_maker, run, employee, pay)

        res = await async_client.get(
            f"/payslips/{payslip['id']}",
            headers=await _login_user(async_client, user),
        )

        assert res.status_code == 404

    @pytest.mark.asyncio
    async def test_get_hides_other_employees_payslip(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
    ):
        user, _, run, pay = await _arrange(session_maker)
        other_employee = await add_employee_to_db(
            session_maker, user["organization_id"]
        )
        payslip, _ = await _add_payslip_to_db(session_maker, run, other_employee, pay)

        res = await async_client.get(
            f"/payslips/{payslip['id']}",
            headers=await _login_user(async_client, user),
        )

        assert res.status_code == 404

    @pytest.mark.asyncio
    async def test_get_hides_payslip_from_another_organization(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
    ):
        _, employee, run, pay = await _arrange(session_maker)
        payslip, _ = await _add_payslip_to_db(session_maker, run, employee, pay)

        other_user, _, _, _ = await _arrange(session_maker)

        res = await async_client.get(
            f"/payslips/{payslip['id']}",
            headers=await _login_user(async_client, other_user),
        )

        assert res.status_code == 404

    @pytest.mark.asyncio
    async def test_get_returns_404_when_payslip_missing(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
    ):
        user, _, _, _ = await _arrange(session_maker)

        res = await async_client.get(
            f"/payslips/{uuid7()}",
            headers=await _login_user(async_client, user),
        )

        assert res.status_code == 404

    @pytest.mark.asyncio
    async def test_get_forbidden_for_non_employee_roles(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
    ):
        user, _, _, _ = await _arrange(session_maker, role_key="payroll_officer")

        res = await async_client.get(
            f"/payslips/{uuid7()}",
            headers=await _login_user(async_client, user),
        )

        assert res.status_code == 403
