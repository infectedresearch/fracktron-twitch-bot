"""Unit tests for Fracktron Core protocol, brain routing, persona, and overlay."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fracktron_core.brain import Brain
from fracktron_core.config import AppConfig, LLMConfig
from fracktron_core.llm import LLMClient
from fracktron_core.manager import OverlayManager
from fracktron_core.personas import (
    UNHANDLED,
    Persona,
    StandardMessage,
)
from fracktron_core.protocol import (
    MSG_INCOMING,
    MSG_NO_RESPONSE,
    MSG_OVERLAY_STATUS,
    MSG_REPLY,
    MSG_SEND_TO_STREAM,
    make_action_result,
    make_incoming,
    make_send_to_stream,
)


class FakeBus:
    """In-memory stand-in for MessageBus."""

    def __init__(self) -> None:
        self.published: list[tuple[str, dict[str, Any]]] = []
        self.action_results: list[dict[str, Any]] = []

    async def connect(self) -> None:
        pass

    async def close(self) -> None:
        pass

    async def publish_to_connector(
        self, connector: str, payload: dict[str, Any]
    ) -> int:
        self.published.append((connector, payload))
        return 1

    async def publish_action_result(self, payload: dict[str, Any]) -> int:
        self.action_results.append(payload)
        return 1


class FakeLLM(LLMClient):
    def __init__(self, reply: str = "hello from fake llm") -> None:
        super().__init__(
            LLMConfig(base_url="http://127.0.0.1:11434/v1", model="test-model")
        )
        self.reply = reply
        self.calls: list[list[dict[str, str]]] = []

    async def chat(self, messages: list[dict[str, str]], **kwargs: Any) -> str:
        self.calls.append(messages)
        return self.reply


class FakeWebSocket:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))


async def test_ping_command_routes_reply_to_twitch() -> None:
    bus = FakeBus()
    brain = Brain(AppConfig(), bus=bus, llm=FakeLLM())

    incoming = make_incoming(
        connector="twitch",
        platform="twitch",
        channel="#MyChannel",
        username="alice",
        text="!ping",
        persona="example",
        bot_account="mybot",
        message_id="msg-1",
    )
    assert incoming["type"] == MSG_INCOMING
    assert incoming["channel"] == "mychannel"

    await brain.process_incoming(incoming)

    assert len(bus.published) == 1
    connector, payload = bus.published[0]
    assert connector == "twitch"
    assert payload["type"] == MSG_REPLY
    assert payload["reply_to"] == "msg-1"
    assert payload["text"] == "pong, @alice!"


async def test_overlay_command_publishes_to_manager_and_replies() -> None:
    bus = FakeBus()
    brain = Brain(AppConfig(), bus=bus, llm=FakeLLM())

    incoming = make_incoming(
        connector="twitch",
        platform="twitch",
        channel="coolstream",
        username="bob",
        text="!overlay big win!",
        persona="example",
        bot_account="mybot",
        message_id="msg-2",
    )
    await brain.process_incoming(incoming)

    assert len(bus.published) == 2
    mgr_conn, mgr_payload = bus.published[0]
    tw_conn, tw_payload = bus.published[1]

    assert mgr_conn == "manager"
    assert mgr_payload["type"] == MSG_SEND_TO_STREAM
    assert mgr_payload["target_channel"] == "coolstream"
    assert mgr_payload["text"] == "big win!"
    assert mgr_payload["username"] == "bob"

    assert tw_conn == "twitch"
    assert tw_payload["type"] == MSG_REPLY


async def test_unaddressed_chat_returns_no_response() -> None:
    bus = FakeBus()
    brain = Brain(AppConfig(), bus=bus, llm=FakeLLM())

    incoming = make_incoming(
        connector="twitch",
        platform="twitch",
        channel="coolstream",
        username="viewer",
        text="just chatting here",
        persona="example",
        bot_account="mybot",
        message_id="msg-3",
    )
    await brain.process_incoming(incoming)

    assert len(bus.published) == 1
    connector, payload = bus.published[0]
    assert connector == "twitch"
    assert payload["type"] == MSG_NO_RESPONSE
    assert payload["reason"] == "not addressed"


async def test_mentioned_chat_calls_llm_with_history() -> None:
    bus = FakeBus()
    llm = FakeLLM(reply="I heard you loud and clear!")
    brain = Brain(AppConfig(), bus=bus, llm=llm)

    # First message builds rolling channel history without triggering a reply.
    await brain.process_incoming(
        make_incoming(
            connector="twitch",
            platform="twitch",
            channel="coolstream",
            username="alice",
            text="what a great stream",
            persona="example",
            bot_account="mybot",
        )
    )
    bus.published.clear()

    # Second message mentions the bot.
    await brain.process_incoming(
        make_incoming(
            connector="twitch",
            platform="twitch",
            channel="coolstream",
            username="bob",
            text="@mybot what did alice just say?",
            persona="example",
            bot_account="mybot",
            metadata={"addressed": True},
        )
    )

    assert len(llm.calls) == 1
    sent_messages = llm.calls[0]
    assert any("what a great stream" in m["content"] for m in sent_messages)
    assert bus.published[0][1]["text"] == "I heard you loud and clear!"


async def test_bot_skips_own_messages() -> None:
    bus = FakeBus()
    brain = Brain(AppConfig(), bus=bus, llm=FakeLLM())

    await brain.process_incoming(
        make_incoming(
            connector="twitch",
            platform="twitch",
            channel="coolstream",
            username="mybot",
            text="!ping",
            persona="example",
            bot_account="mybot",
        )
    )
    assert bus.published[0][1]["type"] == MSG_NO_RESPONSE


async def test_action_result_future_roundtrip() -> None:
    bus = FakeBus()

    class WaitingPersona(Persona):
        name = "waiter"

        async def handle_command(self, message: StandardMessage) -> Any:
            if message.text != "!check":
                return UNHANDLED
            res = await message.ctx.send_to_connector_and_wait(
                "manager",
                {"type": MSG_OVERLAY_STATUS, "target_channel": message.channel},
                timeout=2.0,
            )
            return f"clients={res['data']['connected_clients']}" if res else "timeout"

    brain = Brain(AppConfig(), bus=bus, personas={"waiter": WaitingPersona()})

    task = asyncio.create_task(
        brain.process_incoming(
            make_incoming(
                connector="twitch",
                platform="twitch",
                channel="coolstream",
                username="mod",
                text="!check",
                persona="waiter",
                bot_account="mybot",
            )
        )
    )
    await asyncio.sleep(0.02)
    assert len(bus.published) == 1
    action_id = bus.published[0][1]["action_id"]

    await brain.handle_bus_message(
        "brain:action_results",
        make_action_result(
            action_id=action_id,
            success=True,
            data={"connected_clients": 2},
        ),
    )
    await task
    assert bus.published[-1][1]["text"] == "clients=2"


async def test_overlay_manager_channel_scoping() -> None:
    bus = FakeBus()
    manager = OverlayManager(AppConfig(), bus=bus)

    ws_a = FakeWebSocket()
    ws_b = FakeWebSocket()
    manager._clients["alpha"].add(ws_a)  # type: ignore[arg-type]
    manager._clients["beta"].add(ws_b)  # type: ignore[arg-type]

    await manager.handle_manager_action(
        make_send_to_stream(
            target_channel="alpha",
            media_type="text",
            text="Hello Alpha!",
            username="tester",
            action_id="act-1",
        )
    )

    assert len(ws_a.sent) == 1
    assert ws_a.sent[0]["text"] == "Hello Alpha!"
    assert len(ws_b.sent) == 0
    assert bus.action_results[0]["success"] is True
    assert bus.action_results[0]["data"]["delivered"] == 1


async def test_terminal_ui_banner_and_steps() -> None:
    import io

    from fracktron_core.terminal_ui import TerminalUI, render_banner

    banner = render_banner(color=False)
    lines = banner.splitlines()
    assert len(lines) == 4
    assert all(len(line) == len(lines[0]) for line in lines)
    assert "[■_■]" in banner

    buf = io.StringIO()
    ui = TerminalUI(stream=buf, plain=True)
    ui.print_banner()
    async with ui.step("Redis bus", "redis://localhost:6379/0"):
        pass
    ui.log_chat("your_channel", "viewer42", "!ping")
    ui.log_send("twitch", "frackbot", "pong, @viewer42!")
    ui.log_overlay("your_channel", 'send_to_stream "hi" (delivered=1)')

    out = buf.getvalue()
    assert "[OK]" in out
    assert "CHAT" in out
    assert "SEND" in out
    assert "OBS" in out

