"""Async Redis pub/sub message bus for brain / connector communication.

Channels:
    brain:inbox           - Connectors publish incoming user messages here.
    brain:action_results  - Connectors publish action confirmations here.
    connector:twitch      - Brain publishes actions for the Twitch connector.
    connector:manager     - Brain / connectors publish overlay events here.

Custom connectors (Discord, Kick, YouTube, web chat, etc.) can register
their own channel via ``register_connector("myplatform")`` or publish
directly to ``connector:<name>``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import AsyncIterator
from typing import Any

import redis.asyncio as aioredis

_log = logging.getLogger("fracktron_core.message_bus")

# ---------------------------------------------------------------------------
#  Channel constants
# ---------------------------------------------------------------------------

BRAIN_INBOX = "brain:inbox"
BRAIN_ACTION_RESULTS = "brain:action_results"

CONNECTOR_TWITCH = "connector:twitch"
CONNECTOR_MANAGER = "connector:manager"

CONNECTOR_CHANNELS: dict[str, str] = {
    "twitch": CONNECTOR_TWITCH,
    "manager": CONNECTOR_MANAGER,
}

REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379/0")

_PUBLISH_MAX_RETRIES = 3
_PUBLISH_RETRY_BASE_DELAY = 0.25


def register_connector(name: str, channel: str | None = None) -> str:
    """Register a custom connector name -> Redis channel mapping."""
    key = name.strip().lower()
    ch = channel or f"connector:{key}"
    CONNECTOR_CHANNELS[key] = ch
    return ch


def connector_channel(connector: str) -> str:
    """Resolve a connector name to its Redis pub/sub channel."""
    key = connector.strip().lower()
    return CONNECTOR_CHANNELS.get(key, f"connector:{key}")


class MessageBus:
    """Resilient async Redis pub/sub wrapper.

    Handles JSON serialization, automatic publish retries on transient
    connection drops, and auto-reconnecting subscription loops.
    """

    def __init__(self, redis_url: str | None = None):
        self.redis_url = redis_url or os.environ.get("REDIS_URL", REDIS_URL)
        self._pub: aioredis.Redis | None = None
        self._sub_client: aioredis.Redis | None = None
        self._closed = False

    async def connect(self) -> None:
        """Open the publisher connection and verify Redis is reachable."""
        if self._pub is None:
            self._pub = aioredis.from_url(
                self.redis_url, decode_responses=True
            )
        await self._pub.ping()
        _log.info("Connected to Redis bus at %s", self.redis_url)

    async def close(self) -> None:
        """Close Redis connections."""
        self._closed = True
        for client in (self._pub, self._sub_client):
            if client is not None:
                try:
                    await client.aclose()
                except Exception:
                    pass
        self._pub = None
        self._sub_client = None

    async def _ensure_pub(self) -> aioredis.Redis:
        if self._pub is None:
            self._pub = aioredis.from_url(
                self.redis_url, decode_responses=True
            )
        return self._pub

    async def publish(self, channel: str, payload: dict[str, Any]) -> int:
        """Publish a JSON dict to *channel* with retry on transient drops."""
        encoded = json.dumps(payload, ensure_ascii=False)
        last_err: Exception | None = None
        for attempt in range(_PUBLISH_MAX_RETRIES):
            try:
                client = await self._ensure_pub()
                return int(await client.publish(channel, encoded))
            except Exception as exc:
                last_err = exc
                _log.warning(
                    "Publish to %s failed (attempt %d/%d): %s",
                    channel,
                    attempt + 1,
                    _PUBLISH_MAX_RETRIES,
                    exc,
                )
                if self._pub is not None:
                    try:
                        await self._pub.aclose()
                    except Exception:
                        pass
                    self._pub = None
                if attempt + 1 < _PUBLISH_MAX_RETRIES:
                    await asyncio.sleep(_PUBLISH_RETRY_BASE_DELAY * (2**attempt))
        assert last_err is not None
        raise last_err

    async def publish_to_brain(self, payload: dict[str, Any]) -> int:
        """Publish an incoming message to ``brain:inbox``."""
        return await self.publish(BRAIN_INBOX, payload)

    async def publish_to_connector(
        self, connector: str, payload: dict[str, Any]
    ) -> int:
        """Publish an action to a named connector's channel."""
        return await self.publish(connector_channel(connector), payload)

    async def publish_action_result(self, payload: dict[str, Any]) -> int:
        """Publish an action confirmation to ``brain:action_results``."""
        return await self.publish(BRAIN_ACTION_RESULTS, payload)

    async def subscribe(
        self, *channels: str
    ) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        """Yield ``(channel, payload_dict)`` tuples from one or more channels.

        Automatically reconnects with backoff if Redis restarts or drops
        the subscriber socket.
        """
        if not channels:
            raise ValueError("subscribe() requires at least one channel name")

        backoff = 0.5
        while not self._closed:
            client = aioredis.from_url(self.redis_url, decode_responses=True)
            self._sub_client = client
            pubsub = client.pubsub()
            try:
                await pubsub.subscribe(*channels)
                _log.info("Subscribed to %s", ", ".join(channels))
                backoff = 0.5
                async for raw in pubsub.listen():
                    if self._closed:
                        return
                    if raw.get("type") != "message":
                        continue
                    ch = str(raw.get("channel", ""))
                    data = raw.get("data")
                    try:
                        parsed = json.loads(data) if isinstance(data, str) else data
                    except json.JSONDecodeError:
                        _log.warning("Ignoring non-JSON message on %s", ch)
                        continue
                    if isinstance(parsed, dict):
                        yield ch, parsed
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if self._closed:
                    return
                _log.warning(
                    "Subscription to %s interrupted (%s); reconnecting in %.1fs",
                    channels,
                    exc,
                    backoff,
                )
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2.0, 10.0)
            finally:
                try:
                    await pubsub.aclose()
                except Exception:
                    pass
                try:
                    await client.aclose()
                except Exception:
                    pass
                if self._sub_client is client:
                    self._sub_client = None
