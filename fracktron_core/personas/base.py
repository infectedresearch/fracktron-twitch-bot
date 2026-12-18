"""Core persona abstractions: StandardMessage, BrainContext, and Persona.

Personas never touch Twitch IRC or OBS WebSockets directly. They receive a
platform-neutral ``StandardMessage`` and trigger side effects through
``message.ctx`` (``BrainContext``), which publishes actions onto the Redis
message bus.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass, field
from typing import Any

from ..llm import LLMClient

_log = logging.getLogger("fracktron_core.personas.base")

# Sentinel returned by handle_command() when a message is not a command
# handled by this persona (distinct from None/False which mean "handled,
# stay silent").
UNHANDLED = object()

ACTION_RESULT_TIMEOUT = 5.0
_pending_action_futures: dict[str, asyncio.Future[dict[str, Any]]] = {}


@dataclass(frozen=True)
class IntentionalNoReply:
    """Returned when a persona handled a message and deliberately stayed silent."""

    reason: str = ""


def resolve_action_future(action_id: str, result: dict[str, Any]) -> bool:
    """Resolve a pending action future when a connector reports its result."""
    future = _pending_action_futures.pop(action_id, None)
    if future is not None and not future.done():
        future.set_result(result)
        return True
    return False


def cleanup_stale_action_futures() -> int:
    """Prune already-finished futures from the pending registry."""
    stale = [k for k, f in _pending_action_futures.items() if f.done()]
    for key in stale:
        _pending_action_futures.pop(key, None)
    return len(stale)


class BrainContext:
    """Interface for personas to publish side-effect actions to connectors."""

    async def send_to_connector(
        self, connector: str, action: dict[str, Any]
    ) -> None:
        """Publish an action dict to a named connector (e.g. ``"twitch"``, ``"manager"``)."""

    async def send_to_originator(self, action: dict[str, Any]) -> None:
        """Publish an action to whichever connector originated the message."""

    async def send_to_connector_and_wait(
        self,
        connector: str,
        action: dict[str, Any],
        timeout: float = ACTION_RESULT_TIMEOUT,
    ) -> dict[str, Any] | None:
        """Publish an action and await the connector's ``action_result``."""
        await self.send_to_connector(connector, action)
        return None


class RedisBrainContext(BrainContext):
    """Redis-bus-backed BrainContext used by ``brain.py``."""

    def __init__(
        self,
        bus: Any,
        originating_connector: str,
        originating_channel: str | None = None,
    ):
        self._bus = bus
        self._originating_connector = originating_connector
        self._originating_channel = (
            originating_channel.lstrip("#").lower()
            if originating_channel
            else None
        )

    def _scope_for_manager(self, action: dict[str, Any]) -> dict[str, Any]:
        """Auto-fill ``target_channel`` for overlay actions when omitted."""
        if not action.get("target_channel"):
            ch = action.get("channel") or self._originating_channel or ""
            action["target_channel"] = str(ch).lstrip("#").lower()
        return action

    async def send_to_connector(
        self, connector: str, action: dict[str, Any]
    ) -> None:
        if connector == "manager":
            action = self._scope_for_manager(action)
        await self._bus.publish_to_connector(connector, action)

    async def send_to_originator(self, action: dict[str, Any]) -> None:
        await self.send_to_connector(self._originating_connector, action)

    async def send_to_connector_and_wait(
        self,
        connector: str,
        action: dict[str, Any],
        timeout: float = ACTION_RESULT_TIMEOUT,
    ) -> dict[str, Any] | None:
        action_id = str(action.get("action_id") or uuid.uuid4())
        action["action_id"] = action_id

        loop = asyncio.get_running_loop()
        future: asyncio.Future[dict[str, Any]] = loop.create_future()
        _pending_action_futures[action_id] = future

        try:
            await self.send_to_connector(connector, action)
            return await asyncio.wait_for(future, timeout=timeout)
        except TimeoutError:
            _log.warning(
                "Timed out waiting %.1fs for action_result %s from %s",
                timeout,
                action_id,
                connector,
            )
            return None
        finally:
            _pending_action_futures.pop(action_id, None)


NOOP_CONTEXT = BrainContext()


@dataclass
class StandardMessage:
    """Platform-normalized chat message delivered to personas."""

    platform: str
    channel: str
    username: str
    text: str
    user_id: str | None = None
    message_id: str | None = None
    parent_message_id: str | None = None
    connector: str = "twitch"
    bot_account: str | None = None
    conversation_history: list[tuple[str, str]] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    ctx: BrainContext = field(default_factory=lambda: NOOP_CONTEXT)


class Persona:
    """Base class for custom bot personalities.

    Subclass this and override ``handle_command()`` and/or ``respond()``.
    Return values from ``handle_command()`` / ``respond()``:
      - ``str``: send as a chat reply
      - ``IntentionalNoReply`` or ``None`` / ``False``: stay silent
      - ``UNHANDLED`` (from ``handle_command()`` only): fall through to ``respond()``
    """

    name: str = "base"
    bot_usernames: list[str] = []
    system_prompt: str = "You are a helpful, concise Twitch chat bot."

    def __init__(self, llm: LLMClient | None = None):
        self.llm = llm

    def should_respond(self, message: StandardMessage) -> bool:
        """Quick filter before command/LLM handling.

        Default skips messages authored by the bot's own usernames.
        """
        own = {u.lower() for u in self.bot_usernames}
        if message.bot_account:
            own.add(message.bot_account.lower())
        return message.username.lower() not in own

    async def on_passive_message(self, message: StandardMessage) -> None:
        """Called for every incoming message (even if the bot won't reply)."""

    async def handle_command(self, message: StandardMessage) -> Any:
        """Handle explicit bang-commands (e.g. ``!ping``).

        Return ``UNHANDLED`` to let the message fall through to ``respond()``.
        """
        return UNHANDLED

    async def respond(self, message: StandardMessage) -> Any:
        """Generate a conversational reply (or return None to stay silent)."""
        return None
