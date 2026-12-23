import asyncio
from contextvars import ContextVar
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4, uuid7
from zoneinfo import ZoneInfo

import httpx
import pytest
import pytest_asyncio
from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.api.models.adjustment import Adjustment
from app.api.models.idempotency import RequestIdempotencyKey
from app.api.models.organization import Organization
from app.api.models.payroll_run import PayrollRun, RunOneOffValue
from app.api.models.run_participant import RunParticipant
from app.api.models.statutory_rules import StatutoryRule
from app.api.models.user import User
from app.api.services.payroll_run import PayrollRunService
from app.core.config import get_settings
from app.core.enum import (
    AdjustmentComponent,
    AdjustmentStatus,
    AdjustmentType,
    AppLog,
    ComputationStatus,
    ErrorCode,
    ParticipantAction,
    PayrollRunStatus,
)
from app.database.session import get_session
from app.deps import get_redis_client, read_limiter, write_limiter
from app.main import app
from app.worker.tasks.run import calculate_run
from test.conftest import (
    _login_user,
    _no_rate_limit,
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


_CURRENT_SESSION: ContextVar = ContextVar("current_session")


async def _get_context_session():
    yield _CURRENT_SESSION.get()


def _headers(idempotency_key: str | None = None) -> dict[str, str]:
    headers = {"Idempotency-Key": idempotency_key or uuid4().hex}
    return headers


async def _add_run_to_db(
    session_maker: async_sessionmaker,
    user: dict,
    *,
    rule_id=None,
    **overrides,
) -> dict:
    if rule_id is None:
        rule = await add_statutory_rule_to_db(
            session_maker, user["id"], RULE_EFFECTIVE_FROM
        )
        rule_id = rule["id"]

    run = {
        "id": uuid7(),
        "organization_id": user["organization_id"],
        "period": _run_period(),
        "statutory_rule_id": rule_id,
        "run_status": PayrollRunStatus.DRAFT,
        "computation_status": ComputationStatus.CALCULATED,
        "started_at": datetime.now(UTC),
        "last_enqueued_at": datetime.now(UTC),
    }
    run.update(overrides)

    async with session_maker() as session:
        session.add(PayrollRun(**run))
        await session.commit()

    return run


async def _add_participant_to_db(
    session_maker: async_sessionmaker,
    run: dict,
    user: dict,
    action: ParticipantAction,
) -> dict:
    participant = {
        "id": uuid7(),
        "organization_id": run["organization_id"],
        "user_id": user["id"],
        "payroll_run_id": run["id"],
        "action": action,
    }

    async with session_maker() as session:
        session.add(RunParticipant(**participant))
        await session.commit()

    return participant


async def _get_run(session_maker: async_sessionmaker, run_id) -> PayrollRun | None:
    async with session_maker() as session:
        return await session.scalar(select(PayrollRun).where(PayrollRun.id == run_id))


async def _get_participants(
    session_maker: async_sessionmaker, run_id
) -> list[RunParticipant]:
    async with session_maker() as session:
        res = await session.execute(
            select(RunParticipant).where(RunParticipant.payroll_run_id == run_id)
        )
        return list(res.scalars().all())


async def _get_one_off_values(
    session_maker: async_sessionmaker, run_id
) -> list[RunOneOffValue]:
    async with session_maker() as session:
        res = await session.execute(
            select(RunOneOffValue).where(RunOneOffValue.payroll_run_id == run_id)
        )
        return list(res.scalars().all())


async def _add_adjustment_to_db(
    session_maker: async_sessionmaker,
    run: dict,
    corrected_run: dict,
    employee: dict,
    user: dict,
) -> dict:
    adjustment = {
        "id": uuid7(),
        "organization_id": run["organization_id"],
        "employee_id": employee["id"],
        "payroll_run_id": corrected_run["id"],
        "adjustment_type": AdjustmentType.INCREMENT,
        "component_type": AdjustmentComponent.BASIC,
        "amount": Decimal("1000.00"),
        "status": AdjustmentStatus.PENDING,
        "created_by": user["id"],
        "reason": "Correction",
    }

    async with session_maker() as session:
        session.add(Adjustment(**adjustment))
        await session.commit()

    return adjustment


async def _cleanup_committed(engine: AsyncEngine, org_id, user_id):
    statements = [
        delete(RequestIdempotencyKey).where(
            RequestIdempotencyKey.organization_id == org_id
        ),
        delete(RunOneOffValue).where(RunOneOffValue.organization_id == org_id),
        delete(RunParticipant).where(RunParticipant.organization_id == org_id),
        delete(PayrollRun).where(PayrollRun.organization_id == org_id),
    ]
    if user_id is not None:
        statements.append(
            delete(StatutoryRule).where(StatutoryRule.created_by == user_id)
        )
    statements.extend(
        [
            delete(User).where(User.organization_id == org_id),
            delete(Organization).where(Organization.id == org_id),
        ]
    )

    async with engine.connect() as conn:
        for stmt in statements:
            await conn.execute(stmt)
        await conn.commit()


@pytest_asyncio.fixture
async def mock_task_event():
    with patch.object(calculate_run, "apply_async") as task:
        yield task


class TestStartRun:
    @pytest.mark.asyncio
    async def test_start_run(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
        mock_log_event,
        mock_task_event,
    ):
        user = await admin_user(uuid7())
        employee = await add_employee_to_db(session_maker, user["organization_id"])
        await add_statutory_rule_to_db(
            session_maker, user["id"], RULE_EFFECTIVE_FROM
        )

        res = await async_client.post(
            "/runs",
            headers={
                **_headers(),
                **await _login_user(async_client, user),
            },
            json={
                "employees_one_off_value": [
                    {
                        "employee_id": str(employee["id"]),
                        "bonus": "5000.00",
                        "reimbursement": "1000.00",
                    }
                ]
            },
        )

        assert res.status_code == 202
        data = res.json()["data"]
        assert data["run_status"] == PayrollRunStatus.DRAFT
        assert data["computation_status"] == ComputationStatus.CALCULATING
        assert data["started_at"] is None
        assert data["organization_id"] == str(user["organization_id"])

        run = await _get_run(session_maker, data["id"])
        assert run is not None

        participants = await _get_participants(session_maker, run.id)
        assert [p.action for p in participants] == [ParticipantAction.STARTED]

        one_offs = await _get_one_off_values(session_maker, run.id)
        assert len(one_offs) == 1
        assert one_offs[0].employee_id == employee["id"]

        assert mock_log_event.call_count == 2
        mock_task_event.assert_called_once()

    @pytest.mark.asyncio
    async def test_start_run_replays_idempotent_response(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
        mock_task_event,
    ):
        user = await admin_user(uuid7())
        await add_statutory_rule_to_db(
            session_maker, user["id"], RULE_EFFECTIVE_FROM
        )
        headers = {
            **_headers("replay-key"),
            **await _login_user(async_client, user),
        }

        first = await async_client.post("/runs", headers=headers, json={})
        second = await async_client.post("/runs", headers=headers, json={})

        assert first.status_code == 202
        assert second.status_code == 202
        assert first.json()["data"]["id"] == second.json()["data"]["id"]

        assert mock_task_event.call_count == 1

        async with session_maker() as session:
            res = await session.execute(
                select(PayrollRun).where(
                    PayrollRun.organization_id == user["organization_id"]
                )
            )
            assert len(list(res.scalars().all())) == 1

    @pytest.mark.asyncio
    async def test_start_run_when_previous_run_is_open(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
        mock_task_event,
    ):
        user = await admin_user(uuid7())
        rule = await add_statutory_rule_to_db(
            session_maker, user["id"], RULE_EFFECTIVE_FROM
        )
        await _add_run_to_db(
            session_maker,
            user,
            rule_id=rule["id"],
            period=_run_period(1),
        )

        res = await async_client.post(
            "/runs",
            headers={
                **_headers(),
                **await _login_user(async_client, user),
            },
            json={},
        )

        assert res.status_code == 409
        assert res.json()["error"]["code"] == ErrorCode.PREVIOUS_RUN_OPEN
        assert mock_task_event.call_count == 0

    @pytest.mark.asyncio
    async def test_start_run_when_period_already_exists(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
        mock_task_event,
    ):
        user = await admin_user(uuid7())
        rule = await add_statutory_rule_to_db(
            session_maker, user["id"], RULE_EFFECTIVE_FROM
        )
        await _add_run_to_db(session_maker, user, rule_id=rule["id"])

        res = await async_client.post(
            "/runs",
            headers={
                **_headers(),
                **await _login_user(async_client, user),
            },
            json={},
        )

        assert res.status_code == 409
        assert res.json()["error"]["code"] == ErrorCode.RUN_PERIOD_CONFLICT
        assert mock_task_event.call_count == 0

    @pytest.mark.asyncio
    async def test_start_run_with_unknown_employee(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
        mock_task_event,
    ):
        user = await admin_user(uuid7())
        await add_statutory_rule_to_db(
            session_maker, user["id"], RULE_EFFECTIVE_FROM
        )

        res = await async_client.post(
            "/runs",
            headers={
                **_headers(),
                **await _login_user(async_client, user),
            },
            json={
                "employees_one_off_value": [
                    {"employee_id": str(uuid7()), "bonus": "10.00"}
                ]
            },
        )

        assert res.status_code == 404
        assert res.json()["error"]["code"] == ErrorCode.NOT_FOUND
        assert mock_task_event.call_count == 0

    @pytest.mark.asyncio
    async def test_start_run_forbidden_for_staff(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        mock_task_event,
    ):
        org_id = uuid7()
        user = await add_user(org_id, session_maker, role_key="staff")

        res = await async_client.post(
            "/runs",
            headers={
                **_headers(),
                **await _login_user(async_client, user),
            },
            json={},
        )

        assert res.status_code == 403
        assert res.json()["error"]["code"] == ErrorCode.NOT_PERMITTED
        assert mock_task_event.call_count == 0


class TestIdempotency:
    @pytest.mark.asyncio
    async def test_reused_key_with_different_payload(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
    ):
        user = await admin_user(uuid7())
        employee = await add_employee_to_db(session_maker, user["organization_id"])
        await add_statutory_rule_to_db(
            session_maker, user["id"], RULE_EFFECTIVE_FROM
        )
        key = uuid4().hex
        auth = await _login_user(async_client, user)

        first = await async_client.post(
            "/runs",
            headers={**_headers(key), **auth},
            json={},
        )
        second = await async_client.post(
            "/runs",
            headers={**_headers(key), **auth},
            json={
                "employees_one_off_value": [
                    {"employee_id": str(employee["id"]), "bonus": "10.00"}
                ]
            },
        )

        assert first.status_code == 202
        assert second.status_code == 409
        assert (
            second.json()["error"]["code"]
            == ErrorCode.IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_PAYLOAD
        )

    @pytest.mark.asyncio
    async def test_concurrent_transition_replays_first_response(
        self,
        async_engine: AsyncEngine,
        test_redis_client,
        monkeypatch,
        mock_log_event,
    ):
        org_id = uuid7()
        user = None

        seed_conn = await async_engine.connect()
        try:
            seed_maker = async_sessionmaker(bind=seed_conn, expire_on_commit=False)
            user = await add_user(
                org_id,
                seed_maker,
                role_key="admin",
                email=f"concurrent_{uuid4().hex}@example.com",
            )
            await add_statutory_rule_to_db(
                seed_maker,
                user["id"],
                RULE_EFFECTIVE_FROM,
                version=int(uuid4().int % 1_000_000) + 1,
            )
        finally:
            await seed_conn.close()

        conn1 = await async_engine.connect()
        conn2 = await async_engine.connect()
        session1 = async_sessionmaker(bind=conn1, expire_on_commit=False)()
        session2 = async_sessionmaker(bind=conn2, expire_on_commit=False)()

        first_reached = asyncio.Event()
        release_first = asyncio.Event()
        original_payload = PayrollRunService.run_payload

        async def delayed_payload(service, org, run_id):
            first_reached.set()
            await release_first.wait()
            return await original_payload(service, org, run_id)

        monkeypatch.setattr(PayrollRunService, "run_payload", delayed_payload)

        app.dependency_overrides[get_session] = _get_context_session
        app.dependency_overrides[get_redis_client] = lambda: test_redis_client
        app.dependency_overrides[read_limiter.dependency] = _no_rate_limit
        app.dependency_overrides[write_limiter.dependency] = _no_rate_limit

        try:
            async with (
                LifespanManager(app),
                AsyncClient(
                    transport=ASGITransport(app), base_url="http://localhost/api/v1"
                ) as client,
            ):
                app.state.redis = test_redis_client

                token = _CURRENT_SESSION.set(session1)
                try:
                    auth = await _login_user(client, user)
                finally:
                    _CURRENT_SESSION.reset(token)

                headers = {**_headers(uuid4().hex), **auth}

                async def post_with_session(session):
                    token = _CURRENT_SESSION.set(session)
                    try:
                        return await client.post("/runs", headers=headers, json={})
                    finally:
                        _CURRENT_SESSION.reset(token)

                first_task = asyncio.create_task(post_with_session(session1))
                await asyncio.wait_for(first_reached.wait(), timeout=5)
                second_task = asyncio.create_task(post_with_session(session2))

                await asyncio.sleep(0.25)
                assert not first_task.done()
                assert not second_task.done()
                release_first.set()

                first, second = await asyncio.gather(first_task, second_task)

                assert first.status_code == 202
                assert second.status_code == 202
                assert first.json()["data"]["id"] == second.json()["data"]["id"]

                async with async_engine.connect() as conn:
                    runs = (
                        (
                            await conn.execute(
                                select(PayrollRun).where(
                                    PayrollRun.organization_id == org_id
                                )
                            )
                        )
                        .scalars()
                        .all()
                    )
                    participants = (
                        (
                            await conn.execute(
                                select(RunParticipant).where(
                                    RunParticipant.organization_id == org_id
                                )
                            )
                        )
                        .scalars()
                        .all()
                    )

                assert len(runs) == 1
                assert len(participants) == 1
                assert mock_log_event.call_count == 1
        finally:
            app.dependency_overrides.clear()
            await session1.close()
            await session2.close()
            await conn1.close()
            await conn2.close()
            await _cleanup_committed(
                async_engine, org_id, user["id"] if user is not None else None
            )


class TestGetRuns:
    @pytest.mark.asyncio
    async def test_get_runs(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
    ):
        user = await admin_user(uuid7())
        run = await _add_run_to_db(session_maker, user)

        res = await async_client.get(
            "/runs?limit=10",
            headers=await _login_user(async_client, user),
        )

        assert res.status_code == 200
        data = res.json()["data"]
        assert len(data) == 1
        assert data[0]["id"] == str(run["id"])

    @pytest.mark.asyncio
    async def test_get_runs_when_none_exist(
        self, async_client: httpx.AsyncClient, admin_user
    ):
        user = await admin_user(uuid7())

        res = await async_client.get(
            "/runs?limit=10", headers=await _login_user(async_client, user)
        )

        assert res.status_code == 404
        assert res.json()["error"]["code"] == ErrorCode.NOT_FOUND

    @pytest.mark.asyncio
    async def test_get_run(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
    ):
        user = await admin_user(uuid7())
        run = await _add_run_to_db(session_maker, user)

        res = await async_client.get(
            f"/runs/{run['id']}", headers=await _login_user(async_client, user)
        )

        assert res.status_code == 200
        assert res.json()["data"]["id"] == str(run["id"])

    @pytest.mark.asyncio
    async def test_get_run_not_found(self, async_client: httpx.AsyncClient, admin_user):
        user = await admin_user(uuid7())

        res = await async_client.get(
            f"/runs/{uuid7()}", headers=await _login_user(async_client, user)
        )

        assert res.status_code == 404
        assert res.json()["error"]["code"] == ErrorCode.NOT_FOUND

    @pytest.mark.asyncio
    async def test_get_run_from_another_organization_is_not_found(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
    ):
        owner = await admin_user(uuid7())
        stranger = await admin_user(uuid7())
        run = await _add_run_to_db(session_maker, owner)

        res = await async_client.get(
            f"/runs/{run['id']}", headers=await _login_user(async_client, stranger)
        )

        assert res.status_code == 404
        assert res.json()["error"]["code"] == ErrorCode.NOT_FOUND


class TestRecalculateRun:
    @pytest.mark.asyncio
    async def test_recalculate_draft_run(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
        mock_task_event,
    ):
        user = await admin_user(uuid7())
        rule = await add_statutory_rule_to_db(
            session_maker, user["id"], RULE_EFFECTIVE_FROM
        )
        run = await _add_run_to_db(session_maker, user, rule_id=rule["id"])
        employee = await add_employee_to_db(session_maker, user["organization_id"])

        res = await async_client.post(
            f"/runs/{run['id']}/recalculate",
            headers={
                **_headers(),
                **await _login_user(async_client, user),
            },
            json={
                "employees_one_off_value": [
                    {"employee_id": str(employee["id"]), "bonus": "2500.00"}
                ]
            },
        )

        assert res.status_code == 202
        data = res.json()["data"]
        assert data["run_status"] == PayrollRunStatus.DRAFT
        assert data["computation_status"] == ComputationStatus.CALCULATING

        participants = await _get_participants(session_maker, run["id"])
        assert [p.action for p in participants] == [ParticipantAction.RECALCULATED]
        mock_task_event.assert_called_once()

    @pytest.mark.asyncio
    async def test_recalculate_non_draft_run(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
        mock_task_event,
    ):
        user = await admin_user(uuid7())
        run = await _add_run_to_db(
            session_maker, user, run_status=PayrollRunStatus.IN_REVIEW
        )

        res = await async_client.post(
            f"/runs/{run['id']}/recalculate",
            headers={
                **_headers(),
                **await _login_user(async_client, user),
            },
            json={},
        )

        assert res.status_code == 409
        assert res.json()["error"]["code"] == ErrorCode.RUN_INVALID_STATUS
        assert mock_task_event.call_count == 0

    @pytest.mark.asyncio
    async def test_recalculate_unknown_run(
        self, async_client: httpx.AsyncClient, admin_user, mock_task_event
    ):
        user = await admin_user(uuid7())

        res = await async_client.post(
            f"/runs/{uuid7()}/recalculate",
            headers={
                **_headers(),
                **await _login_user(async_client, user),
            },
            json={},
        )

        assert res.status_code == 404
        assert res.json()["error"]["code"] == ErrorCode.NOT_FOUND
        assert mock_task_event.call_count == 0


class TestRunTransitions:
    @pytest.mark.asyncio
    async def test_submit_calculated_run(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
    ):
        user = await admin_user(uuid7())
        run = await _add_run_to_db(session_maker, user)

        res = await async_client.patch(
            f"/runs/{run['id']}/submit",
            headers={
                **_headers(),
                **await _login_user(async_client, user),
            },
        )

        assert res.status_code == 200
        assert res.json()["data"]["run_status"] == PayrollRunStatus.IN_REVIEW

        participants = await _get_participants(session_maker, run["id"])
        assert [p.action for p in participants] == [ParticipantAction.SUBMITTED]

    @pytest.mark.asyncio
    async def test_submit_requires_calculated_run(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
    ):
        user = await admin_user(uuid7())
        run = await _add_run_to_db(
            session_maker, user, computation_status=ComputationStatus.CALCULATING
        )

        res = await async_client.patch(
            f"/runs/{run['id']}/submit",
            headers={
                **_headers(),
                **await _login_user(async_client, user),
            },
        )

        assert res.status_code == 409
        assert res.json()["error"]["code"] == ErrorCode.RUN_NOT_CALCULATED

    @pytest.mark.asyncio
    async def test_send_back_to_draft(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
    ):
        user = await admin_user(uuid7())
        run = await _add_run_to_db(
            session_maker, user, run_status=PayrollRunStatus.IN_REVIEW
        )

        res = await async_client.patch(
            f"/runs/{run['id']}/send-back",
            headers={
                **_headers(),
                **await _login_user(async_client, user),
            },
            json={"reason": "Numbers need review"},
        )

        assert res.status_code == 200
        assert res.json()["data"]["run_status"] == PayrollRunStatus.DRAFT

        participants = await _get_participants(session_maker, run["id"])
        assert [p.action for p in participants] == [ParticipantAction.SENT_BACK]

    @pytest.mark.asyncio
    async def test_cancel_draft_run(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
    ):
        user = await admin_user(uuid7())
        run = await _add_run_to_db(session_maker, user)

        res = await async_client.patch(
            f"/runs/{run['id']}/cancel",
            headers={
                **_headers(),
                **await _login_user(async_client, user),
            },
        )

        assert res.status_code == 200
        assert res.json()["data"]["run_status"] == PayrollRunStatus.CANCELLED

        participants = await _get_participants(session_maker, run["id"])
        assert [p.action for p in participants] == [ParticipantAction.CANCELLED]

    @pytest.mark.asyncio
    async def test_approve_rejects_a_participant(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
    ):
        user = await admin_user(uuid7())
        run = await _add_run_to_db(
            session_maker, user, run_status=PayrollRunStatus.IN_REVIEW
        )
        await _add_participant_to_db(
            session_maker, run, user, ParticipantAction.SUBMITTED
        )

        res = await async_client.patch(
            f"/runs/{run['id']}/approve",
            headers={
                **_headers(),
                **await _login_user(async_client, user),
            },
        )

        assert res.status_code == 403
        assert res.json()["error"]["code"] == ErrorCode.APPROVER_NOT_ELIGIBLE

    @pytest.mark.asyncio
    async def test_approve_run(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
    ):
        user = await admin_user(uuid7())
        run = await _add_run_to_db(
            session_maker, user, run_status=PayrollRunStatus.IN_REVIEW
        )
        await _add_participant_to_db(
            session_maker, run, user, ParticipantAction.SUBMITTED
        )
        approver = await admin_user(user["organization_id"])

        res = await async_client.patch(
            f"/runs/{run['id']}/approve",
            headers={
                **_headers(),
                **await _login_user(async_client, approver),
            },
        )

        assert res.status_code == 200
        assert res.json()["data"]["run_status"] == PayrollRunStatus.APPROVED

        participants = await _get_participants(session_maker, run["id"])
        assert ParticipantAction.APPROVED in [p.action for p in participants]

    @pytest.mark.asyncio
    async def test_approve_marks_included_adjustments_applied(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
        mock_log_event,
    ):
        user = await admin_user(uuid7())
        employee = await add_employee_to_db(session_maker, user["organization_id"])
        run = await _add_run_to_db(
            session_maker, user, run_status=PayrollRunStatus.IN_REVIEW
        )
        corrected_run = await _add_run_to_db(
            session_maker,
            user,
            rule_id=run["statutory_rule_id"],
            period=_run_period(1),
            run_status=PayrollRunStatus.APPROVED,
        )
        adjustment = await _add_adjustment_to_db(
            session_maker, run, corrected_run, employee, user
        )
        await _add_participant_to_db(
            session_maker, run, user, ParticipantAction.SUBMITTED
        )
        approver = await admin_user(user["organization_id"])

        res = await async_client.patch(
            f"/runs/{run['id']}/approve",
            headers={
                **_headers(),
                **await _login_user(async_client, approver),
            },
        )

        assert res.status_code == 200
        assert res.json()["data"]["run_status"] == PayrollRunStatus.APPROVED

        async with session_maker() as session:
            applied = await session.scalar(
                select(Adjustment).where(Adjustment.id == adjustment["id"])
            )

        assert applied.status == AdjustmentStatus.APPLIED
        assert applied.applied_in_run_id == run["id"]

        events = [
            call.kwargs["kwargs"]["payload"]
            for call in mock_log_event.call_args_list
        ]
        adjustment_log = next(
            event for event in events if event["event"] == AppLog.ADJUSTMENT_LOG
        )

        assert adjustment_log["data"]["previous_values"]["status"] == (
            AdjustmentStatus.PENDING
        )
        assert adjustment_log["data"]["current_values"]["status"] == (
            AdjustmentStatus.APPLIED
        )
        assert adjustment_log["data"]["current_values"]["applied_in_run_id"] == str(
            run["id"]
        )

    @pytest.mark.asyncio
    async def test_approve_rejects_adjustment_creator(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
    ):
        user = await admin_user(uuid7())
        employee = await add_employee_to_db(session_maker, user["organization_id"])
        run = await _add_run_to_db(
            session_maker, user, run_status=PayrollRunStatus.IN_REVIEW
        )
        corrected_run = await _add_run_to_db(
            session_maker,
            user,
            rule_id=run["statutory_rule_id"],
            period=_run_period(1),
            run_status=PayrollRunStatus.APPROVED,
        )
        await _add_adjustment_to_db(
            session_maker, run, corrected_run, employee, user
        )

        res = await async_client.patch(
            f"/runs/{run['id']}/approve",
            headers={
                **_headers(),
                **await _login_user(async_client, user),
            },
        )

        assert res.status_code == 403
        assert res.json()["error"]["code"] == ErrorCode.APPROVER_NOT_ELIGIBLE

    @pytest.mark.asyncio
    async def test_approve_requires_in_review_run(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
    ):
        user = await admin_user(uuid7())
        run = await _add_run_to_db(session_maker, user)

        res = await async_client.patch(
            f"/runs/{run['id']}/approve",
            headers={
                **_headers(),
                **await _login_user(async_client, user),
            },
        )

        assert res.status_code == 409
        assert res.json()["error"]["code"] == ErrorCode.RUN_INVALID_STATUS

    @pytest.mark.asyncio
    async def test_mark_paid(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
    ):
        user = await admin_user(uuid7())
        run = await _add_run_to_db(
            session_maker, user, run_status=PayrollRunStatus.APPROVED
        )

        res = await async_client.patch(
            f"/runs/{run['id']}/mark-paid",
            headers={
                **_headers(),
                **await _login_user(async_client, user),
            },
            json={"payment_reference": "PAY-2026-0001"},
        )

        assert res.status_code == 200
        data = res.json()["data"]
        assert data["run_status"] == PayrollRunStatus.PAID
        assert data["payment_reference"] == "PAY-2026-0001"

        participants = await _get_participants(session_maker, run["id"])
        assert [p.action for p in participants] == [ParticipantAction.PAID]

    @pytest.mark.asyncio
    async def test_mark_paid_requires_approved_run(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
    ):
        user = await admin_user(uuid7())
        run = await _add_run_to_db(
            session_maker, user, run_status=PayrollRunStatus.IN_REVIEW
        )

        res = await async_client.patch(
            f"/runs/{run['id']}/mark-paid",
            headers={
                **_headers(),
                **await _login_user(async_client, user),
            },
            json={"payment_reference": "PAY-2026-0001"},
        )

        assert res.status_code == 409
        assert res.json()["error"]["code"] == ErrorCode.RUN_INVALID_STATUS


class TestRunParticipants:
    @pytest.mark.asyncio
    async def test_get_run_participants(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
    ):
        user = await admin_user(uuid7())
        run = await _add_run_to_db(session_maker, user)
        participant = await _add_participant_to_db(
            session_maker, run, user, ParticipantAction.STARTED
        )

        res = await async_client.get(
            f"/runs/{run['id']}/participants?limit=10",
            headers=await _login_user(async_client, user),
        )

        assert res.status_code == 200
        data = res.json()["data"]
        assert len(data) == 1
        assert data[0]["id"] == str(participant["id"])

    @pytest.mark.asyncio
    async def test_get_run_participants_when_none_exist(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
    ):
        user = await admin_user(uuid7())
        run = await _add_run_to_db(session_maker, user)

        res = await async_client.get(
            f"/runs/{run['id']}/participants?limit=10",
            headers=await _login_user(async_client, user),
        )

        assert res.status_code == 404
        assert res.json()["error"]["code"] == ErrorCode.NOT_FOUND

    @pytest.mark.asyncio
    async def test_get_run_participant(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
    ):
        user = await admin_user(uuid7())
        run = await _add_run_to_db(session_maker, user)
        participant = await _add_participant_to_db(
            session_maker, run, user, ParticipantAction.STARTED
        )

        res = await async_client.get(
            f"/runs/{run['id']}/participants/{participant['id']}",
            headers=await _login_user(async_client, user),
        )

        assert res.status_code == 200
        assert res.json()["data"]["id"] == str(participant["id"])

    @pytest.mark.asyncio
    async def test_get_run_participant_not_found(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
    ):
        user = await admin_user(uuid7())
        run = await _add_run_to_db(session_maker, user)

        res = await async_client.get(
            f"/runs/{run['id']}/participants/{uuid7()}",
            headers=await _login_user(async_client, user),
        )

        assert res.status_code == 404
        assert res.json()["error"]["code"] == ErrorCode.NOT_FOUND


def _summary_payload(**overrides) -> dict:
    summary = {
        "total_payslips": 2,
        "total_gross": "2300.00",
        "total_employee_pension": "176.00",
        "total_employer_pension": "220.00",
        "total_paye": "200.00",
        "total_deductions": "376.00",
        "total_net": "1924.00",
    }
    summary.update(overrides)
    return summary


class TestRunSummary:
    @pytest.mark.asyncio
    async def test_get_run_summary(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
    ):
        user = await admin_user(uuid7())
        run = await _add_run_to_db(session_maker, user, run_summary=_summary_payload())

        res = await async_client.get(
            f"/runs/{run['id']}/summary",
            headers=await _login_user(async_client, user),
        )

        assert res.status_code == 200
        data = res.json()["data"]
        assert data["total_payslips"] == 2
        assert data["total_gross"] == "2300.00"
        assert data["total_employee_pension"] == "176.00"
        assert data["total_employer_pension"] == "220.00"
        assert data["total_paye"] == "200.00"
        assert data["total_deductions"] == "376.00"
        assert data["total_net"] == "1924.00"

    @pytest.mark.asyncio
    async def test_get_run_summary_not_calculated(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
    ):
        user = await admin_user(uuid7())
        run = await _add_run_to_db(session_maker, user)

        res = await async_client.get(
            f"/runs/{run['id']}/summary",
            headers=await _login_user(async_client, user),
        )

        assert res.status_code == 404
        assert res.json()["error"]["code"] == ErrorCode.NOT_FOUND

    @pytest.mark.asyncio
    async def test_get_run_summary_other_org(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
    ):
        user = await admin_user(uuid7())
        run = await _add_run_to_db(session_maker, user, run_summary=_summary_payload())
        other_user = await admin_user(uuid7())

        res = await async_client.get(
            f"/runs/{run['id']}/summary",
            headers=await _login_user(async_client, other_user),
        )

        assert res.status_code == 404
        assert res.json()["error"]["code"] == ErrorCode.NOT_FOUND

    @pytest.mark.asyncio
    async def test_get_run_summary_forbidden_for_employee(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
        employee_user,
    ):
        user = await admin_user(uuid7())
        run = await _add_run_to_db(session_maker, user, run_summary=_summary_payload())
        employee = await employee_user(user["organization_id"])

        res = await async_client.get(
            f"/runs/{run['id']}/summary",
            headers=await _login_user(async_client, employee),
        )

        assert res.status_code == 403


class TestRunSummaries:
    @pytest.mark.asyncio
    async def test_get_run_summaries(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
    ):
        user = await admin_user(uuid7())
        rule = await add_statutory_rule_to_db(
            session_maker, user["id"], RULE_EFFECTIVE_FROM
        )
        approved = await _add_run_to_db(
            session_maker,
            user,
            rule_id=rule["id"],
            run_status=PayrollRunStatus.APPROVED,
            run_summary=_summary_payload(),
        )
        paid = await _add_run_to_db(
            session_maker,
            user,
            rule_id=rule["id"],
            period=_run_period(31),
            run_status=PayrollRunStatus.PAID,
            run_summary=_summary_payload(total_payslips=3, total_net="2886.00"),
        )
        await _add_run_to_db(
            session_maker,
            user,
            rule_id=rule["id"],
            period=_run_period(62),
            run_status=PayrollRunStatus.DRAFT,
        )

        res = await async_client.get(
            "/runs/summaries?limit=10",
            headers=await _login_user(async_client, user),
        )

        assert res.status_code == 200
        data = res.json()["data"]
        assert {d["run_id"] for d in data} == {str(approved["id"]), str(paid["id"])}

        approved_item = next(d for d in data if d["run_id"] == str(approved["id"]))
        assert approved_item["period"] == _run_period().isoformat()
        assert approved_item["run_status"] == PayrollRunStatus.APPROVED
        assert approved_item["total_payslips"] == 2
        assert approved_item["total_net"] == "1924.00"

        paid_item = next(d for d in data if d["run_id"] == str(paid["id"]))
        assert paid_item["total_payslips"] == 3
        assert paid_item["total_net"] == "2886.00"

    @pytest.mark.asyncio
    async def test_get_run_summaries_filters_by_status(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
    ):
        user = await admin_user(uuid7())
        rule = await add_statutory_rule_to_db(
            session_maker, user["id"], RULE_EFFECTIVE_FROM
        )
        await _add_run_to_db(
            session_maker,
            user,
            rule_id=rule["id"],
            run_status=PayrollRunStatus.APPROVED,
            run_summary=_summary_payload(),
        )
        paid = await _add_run_to_db(
            session_maker,
            user,
            rule_id=rule["id"],
            period=_run_period(31),
            run_status=PayrollRunStatus.PAID,
            run_summary=_summary_payload(),
        )

        res = await async_client.get(
            "/runs/summaries?limit=10&run_status=paid",
            headers=await _login_user(async_client, user),
        )

        assert res.status_code == 200
        data = res.json()["data"]
        assert [d["run_id"] for d in data] == [str(paid["id"])]

    @pytest.mark.asyncio
    async def test_get_run_summaries_when_none_exist(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
    ):
        user = await admin_user(uuid7())
        await _add_run_to_db(session_maker, user)

        res = await async_client.get(
            "/runs/summaries?limit=10",
            headers=await _login_user(async_client, user),
        )

        assert res.status_code == 404
        assert res.json()["error"]["code"] == ErrorCode.NOT_FOUND

    @pytest.mark.asyncio
    async def test_get_run_summaries_paginates_with_cursor(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
    ):
        user = await admin_user(uuid7())
        rule = await add_statutory_rule_to_db(
            session_maker, user["id"], RULE_EFFECTIVE_FROM
        )
        created_ids = set()
        for offset in (0, 31, 62):
            run = await _add_run_to_db(
                session_maker,
                user,
                rule_id=rule["id"],
                period=_run_period(offset),
                run_summary=_summary_payload(),
            )
            created_ids.add(str(run["id"]))

        headers = await _login_user(async_client, user)

        first = await async_client.get("/runs/summaries?limit=2", headers=headers)
        assert first.status_code == 200
        first_body = first.json()
        first_ids = {d["run_id"] for d in first_body["data"]}
        assert len(first_ids) == 2
        assert first_body["cursor"]

        second = await async_client.get(
            f"/runs/summaries?limit=2&cursor={first_body['cursor']}", headers=headers
        )
        assert second.status_code == 200
        second_ids = {d["run_id"] for d in second.json()["data"]}
        assert first_ids | second_ids == created_ids


class TestRunRemittance:
    @pytest.mark.asyncio
    async def test_get_run_remittance(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
    ):
        user = await admin_user(uuid7())
        run = await _add_run_to_db(
            session_maker, user, run_summary=_summary_payload()
        )

        res = await async_client.get(
            f"/runs/{run['id']}/remittance",
            headers=await _login_user(async_client, user),
        )

        assert res.status_code == 200
        data = res.json()["data"]
        assert data["run_id"] == str(run["id"])
        assert data["period"] == _run_period().isoformat()
        assert data["run_status"] == PayrollRunStatus.DRAFT
        assert data["statutory_rule_id"] == str(run["statutory_rule_id"])
        assert data["payslip_count"] == 2
        assert data["total_paye"] == "200.00"
        assert data["total_employee_pension"] == "176.00"
        assert data["total_employer_pension"] == "220.00"
        assert data["total_pension"] == "396.00"
        assert data["total_remittance"] == "596.00"

    @pytest.mark.asyncio
    async def test_get_run_remittance_not_calculated(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
    ):
        user = await admin_user(uuid7())
        run = await _add_run_to_db(session_maker, user)

        res = await async_client.get(
            f"/runs/{run['id']}/remittance",
            headers=await _login_user(async_client, user),
        )

        assert res.status_code == 404
        assert res.json()["error"]["code"] == ErrorCode.NOT_FOUND

    @pytest.mark.asyncio
    async def test_get_run_remittance_other_org(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
    ):
        user = await admin_user(uuid7())
        run = await _add_run_to_db(
            session_maker, user, run_summary=_summary_payload()
        )
        other_user = await admin_user(uuid7())

        res = await async_client.get(
            f"/runs/{run['id']}/remittance",
            headers=await _login_user(async_client, other_user),
        )

        assert res.status_code == 404
        assert res.json()["error"]["code"] == ErrorCode.NOT_FOUND

    @pytest.mark.asyncio
    async def test_get_run_remittance_forbidden_for_employee(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
        employee_user,
    ):
        user = await admin_user(uuid7())
        run = await _add_run_to_db(
            session_maker, user, run_summary=_summary_payload()
        )
        employee = await employee_user(user["organization_id"])

        res = await async_client.get(
            f"/runs/{run['id']}/remittance",
            headers=await _login_user(async_client, employee),
        )

        assert res.status_code == 403


class TestRunRemittances:
    @pytest.mark.asyncio
    async def test_get_run_remittances(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
    ):
        user = await admin_user(uuid7())
        rule = await add_statutory_rule_to_db(
            session_maker, user["id"], RULE_EFFECTIVE_FROM
        )
        approved = await _add_run_to_db(
            session_maker,
            user,
            rule_id=rule["id"],
            run_status=PayrollRunStatus.APPROVED,
            run_summary=_summary_payload(),
        )
        paid = await _add_run_to_db(
            session_maker,
            user,
            rule_id=rule["id"],
            period=_run_period(31),
            run_status=PayrollRunStatus.PAID,
            run_summary=_summary_payload(
                total_payslips=3,
                total_employee_pension="264.00",
                total_employer_pension="330.00",
                total_paye="300.00",
            ),
        )
        await _add_run_to_db(
            session_maker,
            user,
            rule_id=rule["id"],
            period=_run_period(62),
            run_status=PayrollRunStatus.DRAFT,
        )

        res = await async_client.get(
            "/runs/remittances?limit=10",
            headers=await _login_user(async_client, user),
        )

        assert res.status_code == 200
        data = res.json()["data"]
        assert {d["run_id"] for d in data} == {str(approved["id"]), str(paid["id"])}

        approved_item = next(d for d in data if d["run_id"] == str(approved["id"]))
        assert approved_item["total_pension"] == "396.00"
        assert approved_item["total_remittance"] == "596.00"

        paid_item = next(d for d in data if d["run_id"] == str(paid["id"]))
        assert paid_item["payslip_count"] == 3
        assert paid_item["total_pension"] == "594.00"
        assert paid_item["total_remittance"] == "894.00"

    @pytest.mark.asyncio
    async def test_get_run_remittances_filters_by_status(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
    ):
        user = await admin_user(uuid7())
        rule = await add_statutory_rule_to_db(
            session_maker, user["id"], RULE_EFFECTIVE_FROM
        )
        await _add_run_to_db(
            session_maker,
            user,
            rule_id=rule["id"],
            run_status=PayrollRunStatus.APPROVED,
            run_summary=_summary_payload(),
        )
        paid = await _add_run_to_db(
            session_maker,
            user,
            rule_id=rule["id"],
            period=_run_period(31),
            run_status=PayrollRunStatus.PAID,
            run_summary=_summary_payload(),
        )

        res = await async_client.get(
            "/runs/remittances?limit=10&run_status=paid",
            headers=await _login_user(async_client, user),
        )

        assert res.status_code == 200
        data = res.json()["data"]
        assert [d["run_id"] for d in data] == [str(paid["id"])]

    @pytest.mark.asyncio
    async def test_get_run_remittances_when_none_exist(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
    ):
        user = await admin_user(uuid7())
        await _add_run_to_db(session_maker, user)

        res = await async_client.get(
            "/runs/remittances?limit=10",
            headers=await _login_user(async_client, user),
        )

        assert res.status_code == 404
        assert res.json()["error"]["code"] == ErrorCode.NOT_FOUND

    @pytest.mark.asyncio
    async def test_get_run_remittances_paginates_with_cursor(
        self,
        async_client: httpx.AsyncClient,
        session_maker: async_sessionmaker,
        admin_user,
    ):
        user = await admin_user(uuid7())
        rule = await add_statutory_rule_to_db(
            session_maker, user["id"], RULE_EFFECTIVE_FROM
        )
        created_ids = set()
        for offset in (0, 31, 62):
            run = await _add_run_to_db(
                session_maker,
                user,
                rule_id=rule["id"],
                period=_run_period(offset),
                run_summary=_summary_payload(),
            )
            created_ids.add(str(run["id"]))

        headers = await _login_user(async_client, user)

        first = await async_client.get("/runs/remittances?limit=2", headers=headers)
        assert first.status_code == 200
        first_body = first.json()
        first_ids = {d["run_id"] for d in first_body["data"]}
        assert len(first_ids) == 2
        assert first_body["cursor"]

        second = await async_client.get(
            f"/runs/remittances?limit=2&cursor={first_body['cursor']}", headers=headers
        )
        assert second.status_code == 200
        second_ids = {d["run_id"] for d in second.json()["data"]}
        assert first_ids | second_ids == created_ids
