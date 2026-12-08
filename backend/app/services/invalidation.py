import asyncio
import json
from uuid import UUID

from redis.exceptions import RedisError

from app.core.errors import GatewayError
from app.services.auth import Authenticator
from app.services.redis_runtime import RedisRuntime


class AuthInvalidation:
    def __init__(self, redis: RedisRuntime, authenticator: Authenticator) -> None:
        self.redis, self.authenticator = redis, authenticator
        self.channel = redis.settings.redis_prefix + ":auth-invalidation"
        self.task: asyncio.Task[None] | None = None
        self.stopping = False

    def start(self) -> None:
        self.task = asyncio.create_task(self.listen(), name="auth-invalidation")

    async def invalidate(
        self, *, tenant_id: UUID | None = None, key_id: UUID | None = None
    ) -> None:
        self.authenticator.evict(tenant_id=tenant_id, key_id=key_id)
        message = json.dumps(
            {
                "tenant_id": str(tenant_id) if tenant_id else None,
                "key_id": str(key_id) if key_id else None,
            }
        )
        try:
            await self.redis.call(lambda: self.redis.client.publish(self.channel, message))
        except GatewayError:
            pass  # Administrative database changes must survive Redis outages in either mode.

    async def listen(self) -> None:
        while True:
            try:
                async with self.redis.client.pubsub() as subscription:
                    await subscription.subscribe(self.channel)
                    while True:
                        message = await subscription.get_message(
                            ignore_subscribe_messages=True, timeout=0.01
                        )
                        if message is not None:
                            try:
                                data = json.loads(message["data"])
                                self.authenticator.evict(
                                    tenant_id=UUID(data["tenant_id"])
                                    if data["tenant_id"]
                                    else None,
                                    key_id=UUID(data["key_id"]) if data["key_id"] else None,
                                )
                            except (ValueError, KeyError, TypeError):
                                self.redis.counters["invalid_invalidation"] += 1
                        await asyncio.sleep(0.01)
            except (RedisError, OSError):
                if self.stopping:
                    return
                self.redis.counters["pubsub_errors"] += 1
                await asyncio.sleep(self.redis.settings.redis_cooldown_seconds)

    async def close(self) -> None:
        self.stopping = True
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
