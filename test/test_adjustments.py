from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import uuid4, uuid7
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.models.adjustment import Adjustment
from app.api.models.employee import Employee
from app.api.models.payroll_run import PayrollRun
from app.api.models.payslip import Payslip
from app.core.config import get_settings
from app.core.enum import (
    AdjustmentComponent,
    AdjustmentStatus,
    AdjustmentType,
    AppLog,
    ComputationStatus,
    ErrorCode,
    PayrollRunStatus,
)
from test.conftest import (
    _login_user,
    add_employee_to_db,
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


async def _add_adjustment_to_db(
    session_maker: async_sessionmaker,
    run: dict,
    employee: dict,
    user: dict,
    **overrides,
) -> dict:
    adjustment = {
        "id": uuid7(),
        "organization_id": run["organization_id"],
        "employee_id": employee["id"],
        "payroll_run_id": run["id"],
        "adjustment_type": AdjustmentType.INCREMENT,
        "component_type": AdjustmentComponent.BASIC,
        "amount": Decimal("1000.00"),
        "status": AdjustmentStatus.PENDING,
        "created_by": user["id"],
        "reason": "Correction",
    }
    adjustment.update(overrides)

    async with session_maker() as session:
        session.add(Adjustment(**adjustment))
        await session.commit()

    return adjustment


async def _add_payslip_to_db(
    session_maker: async_sessionmaker, run: dict, employee: dict
) -> None:
    """an adjustment corrects a payslip, so the employee must have one in the run"""
    async with session_maker() as session:
        session.add(
            Payslip(
                id=uuid7(),
                organization_id=run["organization_id"],
                payroll_run_id=run["id"],
                employee_id=employee["id"],
                gross=Decimal("1150.00"),
                pensionable_pay=Decimal("1100.00"),
                employee_pension=Decimal("88.00"),
                employer_pension=Decimal("110.00"),
                monthly_paye=Decimal("100.00"),
                net_pay=Decimal("962.00"),
            )
        )
        await session.commit()


def _payload(employee: dict, run: dict, **overrides) -> dict:
    payload = {
        "employee_id": str(employee["id"]),
        "payroll_run_id": str(run["id"]),
        "component_type": AdjustmentComponent.BASIC.value,
        "adjustment_type": AdjustmentType.INCREMENT.value,
        "amount": "1500.00",
        "reason": "Missing basic for the period",
    }
    payload.update(overrides)
    return payload


async def _arrange(
    session_maker: async_sessionmaker, role_key: str = "admin"
) -> tuple[dict, dict, dict]:
    user = await add_user(
        uuid7(),
        session_maker,
        role_key=role_key,
        email=f"{role_key}_{uuid4().hex[:8]}@example.com",
    )
    employee = await add_employee_to_db(session_maker, user["organization_id"])
    run = await _add_run_to_db(session_maker, user)
    await _add_payslip_to_db(session_maker, run, employee)
    return user, employee, run


class TestCreateAdjustment:
    @pytest.mark.asyncio
    async def test_create_adjustment(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        mock_log_event,
    ):
        user, employee, run = await _arrange(session_maker)

        res = await async_client.post(
            "/adjustments",
            headers=await _login_user(async_client, user),
            json=_payload(employee, run),
        )

        assert res.status_code == 201
        data = res.json()["data"]
        assert data["employee_id"] == str(employee["id"])
        assert data["payroll_run_id"] == str(run["id"])
        assert data["organization_id"] == str(user["organization_id"])
        assert data["component_type"] == AdjustmentComponent.BASIC
        assert data["status"] == AdjustmentStatus.PENDING

        mock_log_event.assert_called_once()
        payload = mock_log_event.call_args.kwargs["kwargs"]["payload"]
        assert payload["event"] == AppLog.ADJUSTMENT_LOG
        log_data = payload["data"]
        assert log_data["adjustment_id"] == data["id"]
        assert log_data["employee_id"] == str(employee["id"])
        assert log_data["organization_id"] == str(user["organization_id"])
        assert log_data["created_by"] == str(user["id"])
        assert log_data["reason"] == f"Adjustment {data['id']} created"
        assert log_data["previous_values"] is None
        assert log_data["current_values"] == data

        async with session_maker() as session:
            adjustment = await session.scalar(
                select(Adjustment).where(Adjustment.id == data["id"])
            )
        assert adjustment is not None

    @pytest.mark.asyncio
    async def test_create_adjustment_requires_payslip_in_run(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
    ):
        """an employee who was not paid in the run has nothing to correct"""
        user, _, run = await _arrange(session_maker)
        unpaid = await add_employee_to_db(session_maker, user["organization_id"])

        res = await async_client.post(
            "/adjustments",
            headers=await _login_user(async_client, user),
            json=_payload(unpaid, run),
        )

        assert res.status_code == 422
        assert res.json()["error"]["code"] == ErrorCode.ADJUSTMENT_EMPLOYEE_NOT_IN_RUN

    @pytest.mark.asyncio
    async def test_create_adjustment_forbidden_for_staff(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
    ):
        user, employee, run = await _arrange(session_maker, role_key="staff")

        res = await async_client.post(
            "/adjustments",
            headers=await _login_user(async_client, user),
            json=_payload(employee, run),
        )

        assert res.status_code == 403
        assert res.json()["error"]["code"] == ErrorCode.NOT_PERMITTED

    @pytest.mark.asyncio
    async def test_create_adjustment_requires_finalized_run(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
    ):
        user, employee, _ = await _arrange(session_maker)
        draft_run = await _add_run_to_db(
            session_maker,
            user,
            run_status=PayrollRunStatus.DRAFT,
            period=_run_period(1),
        )

        res = await async_client.post(
            "/adjustments",
            headers=await _login_user(async_client, user),
            json=_payload(employee, draft_run),
        )

        assert res.status_code == 409
        assert (
            res.json()["error"]["code"] == ErrorCode.ADJUSTMENT_RUN_NOT_FINAL
        )

    @pytest.mark.asyncio
    async def test_create_adjustment_with_unknown_employee(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
    ):
        user, employee, run = await _arrange(session_maker)

        res = await async_client.post(
            "/adjustments",
            headers=await _login_user(async_client, user),
            json=_payload(employee, run, employee_id=str(uuid7())),
        )

        assert res.status_code == 404
        assert res.json()["error"]["code"] == ErrorCode.NOT_FOUND

    @pytest.mark.asyncio
    async def test_create_adjustment_for_inactive_employee(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
    ):
        user, employee, run = await _arrange(session_maker)

        async with session_maker() as session:
            db_employee = await session.scalar(
                select(Employee).where(Employee.id == employee["id"])
            )
            db_employee.is_active = False
            await session.commit()

        res = await async_client.post(
            "/adjustments",
            headers=await _login_user(async_client, user),
            json=_payload(employee, run),
        )

        assert res.status_code == 201
        assert res.json()["data"]["employee_id"] == str(employee["id"])

    @pytest.mark.asyncio
    async def test_create_adjustment_with_run_from_another_organization(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
    ):
        user, employee, _ = await _arrange(session_maker)
        _, _, stranger_run = await _arrange(session_maker)

        res = await async_client.post(
            "/adjustments",
            headers=await _login_user(async_client, user),
            json=_payload(employee, stranger_run),
        )

        assert res.status_code == 404
        assert res.json()["error"]["code"] == ErrorCode.NOT_FOUND

    @pytest.mark.asyncio
    async def test_create_duplicate_adjustment_conflicts(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
    ):
        user, employee, run = await _arrange(session_maker)
        headers = await _login_user(async_client, user)

        first = await async_client.post(
            "/adjustments", headers=headers, json=_payload(employee, run)
        )
        second = await async_client.post(
            "/adjustments", headers=headers, json=_payload(employee, run)
        )

        assert first.status_code == 201
        assert second.status_code == 409
        assert second.json()["error"]["code"] == ErrorCode.ADJUSTMENT_EXISTS

    @pytest.mark.asyncio
    @pytest.mark.parametrize("amount", ["0", "-100.00"])
    async def test_create_adjustment_rejects_non_positive_amount(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        amount: str,
    ):
        user, employee, run = await _arrange(session_maker)

        res = await async_client.post(
            "/adjustments",
            headers=await _login_user(async_client, user),
            json=_payload(employee, run, amount=amount),
        )

        assert res.status_code == 422
        assert res.json()["error"]["code"] == ErrorCode.VALIDATION_ERROR


class TestGetAdjustment:
    @pytest.mark.asyncio
    async def test_get_adjustment(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
    ):
        user, employee, run = await _arrange(session_maker)
        adjustment = await _add_adjustment_to_db(
            session_maker, run, employee, user
        )

        res = await async_client.get(
            f"/adjustments/{adjustment['id']}",
            headers=await _login_user(async_client, user),
        )

        assert res.status_code == 200
        assert res.json()["data"]["id"] == str(adjustment["id"])

    @pytest.mark.asyncio
    async def test_get_adjustment_not_found(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
    ):
        user, _, _ = await _arrange(session_maker)

        res = await async_client.get(
            f"/adjustments/{uuid7()}",
            headers=await _login_user(async_client, user),
        )

        assert res.status_code == 404
        assert res.json()["error"]["code"] == ErrorCode.NOT_FOUND

    @pytest.mark.asyncio
    async def test_get_adjustment_from_another_organization_is_not_found(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
    ):
        owner, employee, run = await _arrange(session_maker)
        stranger = await add_user(
            uuid7(),
            session_maker,
            role_key="admin",
            email=f"stranger_{uuid4().hex[:8]}@example.com",
        )
        adjustment = await _add_adjustment_to_db(
            session_maker, run, employee, owner
        )

        res = await async_client.get(
            f"/adjustments/{adjustment['id']}",
            headers=await _login_user(async_client, stranger),
        )

        assert res.status_code == 404
        assert res.json()["error"]["code"] == ErrorCode.NOT_FOUND


class TestGetAdjustments:
    @pytest.mark.asyncio
    async def test_get_adjustments(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
    ):
        user, employee, run = await _arrange(session_maker)
        basic = await _add_adjustment_to_db(session_maker, run, employee, user)
        bonus = await _add_adjustment_to_db(
            session_maker,
            run,
            employee,
            user,
            component_type=AdjustmentComponent.BONUS,
        )

        res = await async_client.get(
            "/adjustments?limit=10",
            headers=await _login_user(async_client, user),
        )

        assert res.status_code == 200
        data = res.json()["data"]
        assert {item["id"] for item in data} == {
            str(basic["id"]),
            str(bonus["id"]),
        }

    @pytest.mark.asyncio
    async def test_get_adjustments_when_none_exist(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
    ):
        user, _, _ = await _arrange(session_maker)

        res = await async_client.get(
            "/adjustments?limit=10",
            headers=await _login_user(async_client, user),
        )

        assert res.status_code == 404
        assert res.json()["error"]["code"] == ErrorCode.NOT_FOUND

    @pytest.mark.asyncio
    async def test_get_adjustments_filters_by_component(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
    ):
        user, employee, run = await _arrange(session_maker)
        await _add_adjustment_to_db(session_maker, run, employee, user)
        bonus = await _add_adjustment_to_db(
            session_maker,
            run,
            employee,
            user,
            component_type=AdjustmentComponent.BONUS,
        )

        res = await async_client.get(
            f"/adjustments?limit=10&component_type={AdjustmentComponent.BONUS}",
            headers=await _login_user(async_client, user),
        )

        assert res.status_code == 200
        data = res.json()["data"]
        assert [item["id"] for item in data] == [str(bonus["id"])]

    @pytest.mark.asyncio
    async def test_get_adjustments_paginates_with_cursor(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
    ):
        user, employee, run = await _arrange(session_maker)
        await _add_adjustment_to_db(session_maker, run, employee, user)
        await _add_adjustment_to_db(
            session_maker,
            run,
            employee,
            user,
            component_type=AdjustmentComponent.BONUS,
        )
        headers = await _login_user(async_client, user)

        first = await async_client.get(
            "/adjustments?limit=1", headers=headers
        )
        assert first.status_code == 200
        first_page = first.json()
        assert len(first_page["data"]) == 1
        assert first_page["cursor"] is not None

        second = await async_client.get(
            f"/adjustments?limit=1&cursor={first_page['cursor']}",
            headers=headers,
        )
        assert second.status_code == 200
        second_page = second.json()
        assert len(second_page["data"]) == 1
        assert (
            second_page["data"][0]["id"] != first_page["data"][0]["id"]
        )

    @pytest.mark.asyncio
    async def test_get_adjustments_forbidden_for_staff(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
    ):
        user, employee, run = await _arrange(session_maker, role_key="staff")
        await _add_adjustment_to_db(session_maker, run, employee, user)

        res = await async_client.get(
            "/adjustments?limit=10",
            headers=await _login_user(async_client, user),
        )

        assert res.status_code == 403
        assert res.json()["error"]["code"] == ErrorCode.NOT_PERMITTED
