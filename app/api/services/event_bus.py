import asyncio
import json
from collections.abc import AsyncIterator
from uuid import UUID

import sentry_sdk
import sentry_sdk.logger as sentry_logger
from redis import Redis as SyncRedis
from redis.asyncio import Redis

from app.core.enum import EventType

IDLE_TIMEOUT = 30
MAX_EVENT_TYPE_LENGTH = 128
MAX_EVENT_PAYLOAD_BYTES = 256_000


class EventBus:
    def __init__(self, async_redis: Redis = None, sync_redis: SyncRedis = None):
        self.sync_redis = sync_redis
        self.async_redis = async_redis

        self._pubsub = None

    @property
    def pubsub(self):
        return self._pubsub

    @pubsub.setter
    def pubsub(self, pubsub):
        self._pubsub = pubsub

    def set_pubsub(self):
        pubsub = self.async_redis.pubsub()
        self.pubsub = pubsub

    async def close_pubsub(self):
        await self.pubsub.close()

    def publish(
        self,
        org_id: UUID,
        state_id: UUID,
        event_type: EventType,
        payload: dict,
    ) -> None:
        if len(event_type) > MAX_EVENT_TYPE_LENGTH:
            sentry_logger.error("Invalid event type")
            return

        channel = f"events:{org_id}"
        message = {
            "event_type": event_type,
            "data": payload,
            "event_id": str(state_id),
        }

        message_json = json.dumps(message)
        if len(message_json.encode("utf-8")) > MAX_EVENT_PAYLOAD_BYTES:
            sentry_logger.error("Event payload too large")
            return

        try:
            self.sync_redis.publish(channel, message_json)
            sentry_logger.info(f"Event published: {channel} type={event_type}")
        except Exception as exc:
            sentry_sdk.capture_exception(exc)
            sentry_logger.error("Failed to publish event")

            raise

    async def subscribe(
        self,
        channel: str,
    ) -> AsyncIterator[dict]:
        try:
            await self.pubsub.subscribe(channel)
            sentry_logger.info(f"Subscribed to channel: {channel}")
        except Exception:  # noqa: BLE001
            sentry_logger.error(f"Subscription error for {channel}")

    async def unsubscribe(self, channel: str):
        try:
            await self.pubsub.unsubscribe(channel)
            sentry_logger.info(f"Unsubscribed from channel: {channel}")
        except Exception:  # noqa: BLE001
            sentry_logger.error(f"Error while unsubscribing: {channel}")

    async def get_message(self):
        return await asyncio.wait_for(
            self.pubsub.get_message(ignore_subscribe_messages=True),
            timeout=IDLE_TIMEOUT,
        )
