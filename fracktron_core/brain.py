"""Central Brain process — persona routing and LLM dispatch over Redis.

Subscribes to ``brain:inbox`` and ``brain:action_results``. For every
incoming message from a connector:
  1. Resolves the target Persona by name
  2. Calls ``persona.on_passive_message(msg)``
  3. Checks ``persona.should_respond(msg)``
  4. Calls ``persona.handle_command(msg)``; if ``UNHANDLED``, falls through
     to ``persona.respond(msg)``
  5. Publishes ``MSG_REPLY`` or ``MSG_NO_RESPONSE`` back to the originating
     connector's Redis channel.

Run standalone:
    python -m fracktron_core.brain
"""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict, deque
from typing import Any

from .config import AppConfig, load_config
from .llm import LLMClient
from .message_bus import BRAIN_ACTION_RESULTS, BRAIN_INBOX, MessageBus
from .personas import (
    UNHANDLED,
    ExamplePersona,
    IntentionalNoReply,
    Persona,
    RedisBrainContext,
    StandardMessage,
    resolve_action_future,
)
from .protocol import (
    MSG_ACTION_RESULT,
    MSG_INCOMING,
    make_no_response,
    make_reply,
)

_log = logging.getLogger("fracktron_core.brain")


class Brain:
    """Routes incoming connector messages to registered personas."""

    def __init__(
        self,
        config: AppConfig,
        *,
        bus: MessageBus | None = None,
        llm: LLMClient | None = None,
        personas: dict[str, Persona] | None = None,
        ui: Any | None = None,
    ):
        self.config = config
        self.bus = bus or MessageBus(config.redis_url)
        self.llm = llm or LLMClient(config.llm)
        self.ui = ui
        self._personas: dict[str, Persona] = {}
        self._history: dict[tuple[str, str], deque[tuple[str, str]]] = defaultdict(
            lambda: deque(maxlen=max(1, config.history_limit))
        )
        self._tasks: set[asyncio.Task[Any]] = set()

        if personas:
            for p in personas.values():
                self.register_persona(p)
        else:
            self.register_persona(ExamplePersona(llm=self.llm))

    def register_persona(self, persona: Persona) -> None:
        """Register a persona instance by its ``name`` attribute."""
        self._personas[persona.name.lower()] = persona
        _log.info("Registered persona '%s'", persona.name)

    def get_persona(self, name: str | None) -> Persona | None:
        if name and name.lower() in self._personas:
            return self._personas[name.lower()]
        if "example" in self._personas:
            return self._personas["example"]
        return next(iter(self._personas.values()), None)

    def _record_history(
        self, platform: str, channel: str, username: str, text: str
    ) -> None:
        key = (platform.lower(), channel.lstrip("#").lower())
        self._history[key].append((username, text))

    def _get_history(self, platform: str, channel: str) -> list[tuple[str, str]]:
        key = (platform.lower(), channel.lstrip("#").lower())
        return list(self._history[key])

    async def handle_bus_message(
        self, redis_channel: str, payload: dict[str, Any]
    ) -> None:
        """Dispatch a single message received from Redis."""
        msg_type = payload.get("type")

        if redis_channel == BRAIN_ACTION_RESULTS or msg_type == MSG_ACTION_RESULT:
            action_id = payload.get("action_id")
            if action_id:
                resolve_action_future(str(action_id), payload)
            return

        if msg_type != MSG_INCOMING:
            return

        await self.process_incoming(payload)

    async def process_incoming(self, payload: dict[str, Any]) -> None:
        """Route one ``MSG_INCOMING`` payload through the target persona."""
        connector = str(payload.get("connector") or "twitch")
        platform = str(payload.get("platform") or connector)
        channel = str(payload.get("channel") or "").lstrip("#").lower()
        username = str(payload.get("username") or "")
        text = str(payload.get("text") or "")
        msg_id = str(payload.get("id") or "")
        bot_account = payload.get("bot_account")
        persona_name = payload.get("persona")

        persona = self.get_persona(persona_name)
        if persona is None:
            _log.warning("No persona registered to handle message %s", msg_id)
            return

        history_snapshot = self._get_history(platform, channel)
        self._record_history(platform, channel, username, text)
        if self.ui is not None:
            self.ui.log_chat(channel, username, text)

        ctx = RedisBrainContext(
            bus=self.bus,
            originating_connector=connector,
            originating_channel=channel,
        )
        msg = StandardMessage(
            platform=platform,
            channel=channel,
            username=username,
            text=text,
            user_id=payload.get("user_id"),
            message_id=msg_id,
            parent_message_id=payload.get("parent_message_id"),
            connector=connector,
            bot_account=bot_account,
            conversation_history=history_snapshot,
            metadata=dict(payload.get("metadata") or {}),
            ctx=ctx,
        )

        try:
            await persona.on_passive_message(msg)
        except Exception:
            _log.exception("on_passive_message failed for persona '%s'", persona.name)

        if not persona.should_respond(msg):
            await self.bus.publish_to_connector(
                connector,
                make_no_response(
                    reply_to=msg_id,
                    channel=channel,
                    reason="filtered_by_should_respond",
                    bot_account=bot_account,
                ),
            )
            return

        try:
            result = await persona.handle_command(msg)
            if result is UNHANDLED:
                result = await persona.respond(msg)
        except Exception:
            _log.exception("Persona '%s' failed on message %s", persona.name, msg_id)
            result = None

        if isinstance(result, str) and result.strip():
            reply_text = result.strip()
            self._record_history(
                platform,
                channel,
                str(bot_account or persona.name),
                reply_text,
            )
            await self.bus.publish_to_connector(
                connector,
                make_reply(
                    reply_to=msg_id,
                    channel=channel,
                    text=reply_text,
                    bot_account=bot_account,
                    persona=persona.name,
                    reply_parent_msg_id=msg_id,
                ),
            )
            if self.ui is not None:
                self.ui.log_send(
                    connector, str(bot_account or persona.name), reply_text
                )
        else:
            reason = (
                result.reason
                if isinstance(result, IntentionalNoReply)
                else "no_reply"
            )
            await self.bus.publish_to_connector(
                connector,
                make_no_response(
                    reply_to=msg_id,
                    channel=channel,
                    reason=reason,
                    bot_account=bot_account,
                ),
            )

    def _spawn(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def run(self) -> None:
        """Connect to Redis and process messages until cancelled."""
        await self.bus.connect()
        _log.info(
            "Brain listening on %s and %s (personas: %s)",
            BRAIN_INBOX,
            BRAIN_ACTION_RESULTS,
            ", ".join(self._personas.keys()),
        )
        try:
            async for ch, payload in self.bus.subscribe(
                BRAIN_INBOX, BRAIN_ACTION_RESULTS
            ):
                if ch == BRAIN_ACTION_RESULTS:
                    # Resolve action futures immediately on the loop.
                    await self.handle_bus_message(ch, payload)
                else:
                    # Process chat messages concurrently so slow LLM calls
                    # never block fast commands or other channels.
                    self._spawn(self.handle_bus_message(ch, payload))
        finally:
            for task in list(self._tasks):
                task.cancel()
            await self.llm.close()
            await self.bus.close()


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    config = load_config()
    brain = Brain(config)
    await brain.run()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
