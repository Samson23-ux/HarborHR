import asyncio
import json
from datetime import UTC, date, datetime
from types import SimpleNamespace
from uuid import uuid4, uuid7

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.schemas.payroll_run import PayrollRunResponse
from app.api.services.event_bus import (
    MAX_EVENT_PAYLOAD_BYTES,
    MAX_EVENT_TYPE_LENGTH,
    EventBus,
)
from app.api.services.events import RETRY_SSE, EventService
from app.core.enum import ComputationStatus, ErrorCode, EventType, PayrollRunStatus
from app.deps import get_event_service, get_log_state_service
from app.main import app
from test.conftest import _login_user, add_user


class FakeEventBus:
    """Mirrors redis pubsub: get_message returns None when nothing arrives within
    the idle timeout (one ping each). After `idle_polls` of those it raises
    CancelledError, which the stream treats as the client going away"""

    def __init__(self, messages=None, error=None, idle_polls=1):
        self.messages = list(messages or [])
        self.error = error
        self.idle_polls = idle_polls
        self.set_pubsub_calls = 0
        self.subscribed = []
        self.unsubscribed = []
        self.closed = 0

    def set_pubsub(self):
        self.set_pubsub_calls += 1

    async def subscribe(self, channel):
        self.subscribed.append(channel)

    async def unsubscribe(self, channel):
        self.unsubscribed.append(channel)

    async def close_pubsub(self):
        self.closed += 1

    async def get_message(self):
        if self.error is not None:
            raise self.error
        if self.messages:
            return self.messages.pop(0)
        if self.idle_polls > 0:
            self.idle_polls -= 1
            return None
        raise asyncio.CancelledError


class FakeRequest:
    def __init__(self, disconnect_after=None):
        self.checks = 0
        self.disconnect_after = disconnect_after

    async def is_disconnected(self):
        self.checks += 1
        if self.disconnect_after is None:
            return False
        return self.checks > self.disconnect_after


class FakeLogService:
    def __init__(self, logs=None):
        self.logs = logs or []
        self.calls = []

    async def get_state_logs(self, last_event_id, **filters):
        self.calls.append((last_event_id, filters))
        return self.logs


class FakeSyncRedis:
    def __init__(self, error=None):
        self.error = error
        self.published = []

    def publish(self, channel, message):
        if self.error is not None:
            raise self.error
        self.published.append((channel, message))
        return 1


def _payroll_run(org_id, **overrides):
    run = {
        "id": uuid7(),
        "organization_id": org_id,
        "period": date(2026, 1, 1),
        "statutory_rule_id": uuid7(),
        "last_enqueued_at": datetime.now(UTC),
        "run_status": PayrollRunStatus.DRAFT,
        "computation_status": ComputationStatus.CALCULATED,
        "payment_reference": None,
        "started_at": None,
        "ended_at": None,
        "updated_at": None,
        "created_at": datetime.now(UTC),
    }
    run.update(overrides)
    return SimpleNamespace(**run)


def _log_entry(
    log_id, payroll_run, current_value: ComputationStatus = ComputationStatus.CALCULATED
):
    """replay reports the status the log recorded, not the run's current one"""
    return SimpleNamespace(
        id=log_id, payroll_run=payroll_run, current_value=current_value
    )


def _user(org_id):
    return SimpleNamespace(organization_id=org_id)


async def _collect(generator):
    return [chunk async for chunk in generator]


@pytest.fixture
def fake_event_service(async_client: AsyncClient):
    service = EventService(event_bus=FakeEventBus())
    log_service = FakeLogService()

    app.dependency_overrides[get_event_service] = lambda: service
    app.dependency_overrides[get_log_state_service] = lambda: log_service

    yield service, log_service

    app.dependency_overrides.pop(get_event_service, None)
    app.dependency_overrides.pop(get_log_state_service, None)


class TestEventBusPublish:
    def test_publishes_json_message_on_org_channel(self):
        org_id = uuid7()
        state_id = uuid7()
        redis = FakeSyncRedis()
        bus = EventBus(sync_redis=redis)

        bus.publish(org_id, state_id, EventType.RUN_COMPLETED, {"net": "100.00"})

        assert len(redis.published) == 1
        channel, message = redis.published[0]
        assert channel == f"events:{org_id}"
        assert json.loads(message) == {
            "event_type": EventType.RUN_COMPLETED,
            "data": {"net": "100.00"},
            "event_id": str(state_id),
        }

    def test_skips_invalid_event_type(self):
        redis = FakeSyncRedis()
        bus = EventBus(sync_redis=redis)

        bus.publish(
            uuid7(), uuid7(), "a" * (MAX_EVENT_TYPE_LENGTH + 1), {"net": "100.00"}
        )

        assert redis.published == []

    def test_skips_oversized_payload(self):
        redis = FakeSyncRedis()
        bus = EventBus(sync_redis=redis)

        bus.publish(
            uuid7(),
            uuid7(),
            EventType.RUN_COMPLETED,
            {"blob": "a" * (MAX_EVENT_PAYLOAD_BYTES + 1)},
        )

        assert redis.published == []

    def test_reraises_publish_failure(self):
        redis = FakeSyncRedis(error=RuntimeError("redis down"))
        bus = EventBus(sync_redis=redis)

        with pytest.raises(RuntimeError):
            bus.publish(uuid7(), uuid7(), EventType.RUN_FAILED, {})


class TestEventGenerator:
    @pytest.mark.asyncio
    async def test_streams_live_message(self):
        org_id = uuid7()
        event_id = uuid7()
        payload = PayrollRunResponse.model_validate(_payroll_run(org_id)).model_dump(
            mode="json"
        )
        message = {
            "event_type": EventType.RUN_COMPLETED,
            "data": payload,
            "event_id": str(event_id),
        }
        bus = FakeEventBus(messages=[{"data": json.dumps(message)}])
        service = EventService(event_bus=bus)

        chunks = await _collect(
            service.event_generator(
                FakeRequest(), _user(org_id), None, FakeLogService()
            )
        )

        assert len(chunks) == 2
        body = chunks[0].decode()
        assert f"event: {EventType.RUN_COMPLETED}" in body
        assert f"id: {event_id}" in body
        assert f"retry: {RETRY_SSE}" in body
        assert json.loads(body.split("data: ", 1)[1].split("\n", 1)[0]) == payload
        assert chunks[1] == ": ping \n\n"

        assert bus.set_pubsub_calls == 1
        assert bus.subscribed == [f"events:{org_id}"]
        assert bus.unsubscribed == [f"events:{org_id}"]
        assert bus.closed == 1

    @pytest.mark.asyncio
    async def test_emits_ping_on_idle_timeout(self):
        bus = FakeEventBus()
        service = EventService(event_bus=bus)

        chunks = await _collect(
            service.event_generator(
                FakeRequest(), _user(uuid7()), None, FakeLogService()
            )
        )

        assert chunks == [": ping \n\n"]
        assert bus.closed == 1

    @pytest.mark.asyncio
    async def test_skips_malformed_message(self):
        bus = FakeEventBus(messages=[{"data": "{not-json"}])
        service = EventService(event_bus=bus)

        chunks = await _collect(
            service.event_generator(
                FakeRequest(), _user(uuid7()), None, FakeLogService()
            )
        )

        assert chunks == [": ping \n\n"]
        assert bus.closed == 1

    @pytest.mark.asyncio
    async def test_does_not_query_logs_without_last_event_id(self):
        org_id = uuid7()
        log_service = FakeLogService(logs=[_log_entry(uuid7(), _payroll_run(org_id))])
        service = EventService(event_bus=FakeEventBus())

        await _collect(
            service.event_generator(FakeRequest(), _user(org_id), None, log_service)
        )

        assert log_service.calls == []

    @pytest.mark.asyncio
    async def test_stops_when_client_disconnects(self):
        org_id = uuid7()
        bus = FakeEventBus(
            messages=[{"data": json.dumps({"event_type": "run_completed"})}]
        )
        service = EventService(event_bus=bus)

        chunks = await _collect(
            service.event_generator(
                FakeRequest(disconnect_after=0), _user(org_id), None, FakeLogService()
            )
        )

        assert chunks == []
        assert bus.unsubscribed == [f"events:{org_id}"]
        assert bus.closed == 1

    @pytest.mark.asyncio
    async def test_unsubscribes_when_bus_raises(self):
        org_id = uuid7()
        bus = FakeEventBus(error=RuntimeError("boom"))
        service = EventService(event_bus=bus)

        # the response has already started, so the error is logged and the stream
        # ends instead of raising; the client reconnects with Last-Event-ID
        chunks = await _collect(
            service.event_generator(
                FakeRequest(), _user(org_id), None, FakeLogService()
            )
        )

        assert chunks == []
        assert bus.unsubscribed == [f"events:{org_id}"]
        assert bus.closed == 1

    @pytest.mark.asyncio
    async def test_replays_missed_events_after_last_event_id(self):
        org_id = uuid7()
        last_event_id = uuid7()
        log = _log_entry(uuid7(), _payroll_run(org_id))
        log_service = FakeLogService(logs=[log])
        service = EventService(event_bus=FakeEventBus())

        chunks = await _collect(
            service.event_generator(
                FakeRequest(), _user(org_id), last_event_id, log_service
            )
        )

        assert log_service.calls == [(last_event_id, {"organization_id": org_id})]
        body = chunks[0].decode()
        assert f"event: {EventType.RUN_COMPLETED}" in body
        assert f"id: {log.id}" in body


class TestStreamEventsEndpoint:
    @pytest.mark.asyncio
    async def test_requires_authentication(
        self, async_client: AsyncClient, fake_event_service
    ):
        res = await async_client.get("/events")

        assert res.status_code == 401
        assert res.json()["error"]["code"] == ErrorCode.TOKEN_MISSING

    @pytest.mark.asyncio
    @pytest.mark.parametrize("role_key", ["staff", "employee"])
    async def test_forbidden_for_non_payroll_roles(
        self,
        async_client: AsyncClient,
        session_maker: async_sessionmaker,
        fake_event_service,
        role_key,
    ):
        user = await add_user(
            uuid7(),
            session_maker,
            role_key=role_key,
            email=f"{role_key}_{uuid4().hex[:8]}@example.com",
        )

        res = await async_client.get(
            "/events", headers=await _login_user(async_client, user)
        )

        assert res.status_code == 403
        assert res.json()["error"]["code"] == ErrorCode.NOT_PERMITTED

    @pytest.mark.asyncio
    @pytest.mark.parametrize("role_key", ["admin", "payroll_officer"])
    async def test_allowed_for_payroll_roles(
        self,
        async_client: AsyncClient,
        session_maker: async_sessionmaker,
        fake_event_service,
        role_key,
    ):
        user = await add_user(
            uuid7(),
            session_maker,
            role_key=role_key,
            email=f"{role_key}_{uuid4().hex[:8]}@example.com",
        )

        res = await async_client.get(
            "/events", headers=await _login_user(async_client, user)
        )

        assert res.status_code == 200

    @pytest.mark.asyncio
    @pytest.mark.parametrize("role_key", ["admin", "payroll_officer"])
    async def test_events_receieved_for_payroll_roles(
        self,
        async_client: AsyncClient,
        session_maker: async_sessionmaker,
        fake_event_service,
        role_key,
    ):
        org_id = uuid7()
        event_id = uuid4()

        payload = PayrollRunResponse.model_validate(_payroll_run(org_id)).model_dump(
            mode="json"
        )

        message = {
            "event_type": EventType.RUN_COMPLETED,
            "data": payload,
            "event_id": str(event_id),
        }

        event_service, _ = fake_event_service
        event_service.event_bus.messages = [{"data": json.dumps(message)}]

        user = await add_user(
            uuid7(),
            session_maker,
            role_key=role_key,
            email=f"{role_key}_{uuid4().hex[:8]}@example.com",
        )

        async with async_client.stream(
            "GET", "/events", headers=await _login_user(async_client, user)
        ) as res:
            messages = []
            async for line in res.aiter_lines():
                if line == "":
                    continue

                if line.startswith("data:"):
                    line = json.loads(line.split("data: ")[1])

                messages.append(line)

        assert f"id: {event_id}" in messages
        assert f"event: {EventType.RUN_COMPLETED}" in messages
        assert f"retry: {RETRY_SSE}" in messages
        assert payload in messages
        assert ": ping " in messages

    @pytest.mark.asyncio
    @pytest.mark.parametrize("role_key", ["admin", "payroll_officer"])
    async def test_events_replayed_for_payroll_roles(
        self,
        async_client: AsyncClient,
        session_maker: async_sessionmaker,
        fake_event_service,
        role_key,
    ):
        org_id = uuid7()
        log_id = uuid7()

        payroll = _payroll_run(org_id)

        _, log_service = fake_event_service
        log_service.logs = [_log_entry(log_id, payroll)]

        payload = PayrollRunResponse.model_validate(payroll).model_dump(
            mode="json"
        )

        user = await add_user(
            uuid7(),
            session_maker,
            role_key=role_key,
            email=f"{role_key}_{uuid4().hex[:8]}@example.com",
        )

        headers = await _login_user(async_client, user)
        headers["Last-Event-ID"] = str(log_id)

        async with async_client.stream("GET", "/events", headers=headers) as res:
            messages = []
            async for line in res.aiter_lines():
                if line == "":
                    continue

                if line.startswith("data:"):
                    line = json.loads(line.split("data: ")[1])

                messages.append(line)

        assert f"id: {log_id}" in messages
        assert f"event: {EventType.RUN_COMPLETED}" in messages
        assert f"retry: {RETRY_SSE}" in messages
        assert payload in messages
        assert ": ping " in messages
