"""Redis Pub/Sub transport for per-user resume status notifications."""

import json
import logging
from collections.abc import AsyncIterator

from redis.asyncio import Redis
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)


class ResumeStatusEventBus:
    def __init__(self, redis_url: str) -> None:
        self._redis_url = redis_url

    @staticmethod
    def channel_for_user(user_id: int) -> str:
        return f"resume-status:user:{user_id}"

    async def publish(self, user_id: int, resume_id: str, status: str) -> None:
        client = Redis.from_url(self._redis_url, decode_responses=True)
        try:
            await client.publish(
                self.channel_for_user(user_id),
                json.dumps({"resume_id": resume_id, "status": status}),
            )
        except RedisError:
            logger.exception("Could not publish resume status update")
        finally:
            await client.aclose()

    async def stream(self, user_id: int) -> AsyncIterator[bytes]:
        client = Redis.from_url(self._redis_url, decode_responses=True)
        subscription = client.pubsub()
        channel = self.channel_for_user(user_id)
        subscribed = False
        try:
            await subscription.subscribe(channel)
            subscribed = True
            yield b"event: ready\ndata: {}\n\n"
            while True:
                message = await subscription.get_message(
                    ignore_subscribe_messages=True,
                    timeout=15.0,
                )
                if message is None:
                    yield b": keep-alive\n\n"
                    continue
                yield f"event: resume-status\ndata: {message['data']}\n\n".encode("utf-8")
        finally:
            if subscribed:
                await subscription.unsubscribe(channel)
            await subscription.aclose()
            await client.aclose()
