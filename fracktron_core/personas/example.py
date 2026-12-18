"""Barebones example persona demonstrating commands, LLM chat, and overlay alerts.

Use this as a starting point for your own persona: subclass ``Persona``,
register it in ``brain.py``, and point a bot in ``config.json`` at its name.
"""

from __future__ import annotations

import logging
from typing import Any

from ..protocol import make_send_to_stream
from .base import UNHANDLED, IntentionalNoReply, Persona, StandardMessage

_log = logging.getLogger("fracktron_core.personas.example")

MAX_TWITCH_LEN = 450


class ExamplePersona(Persona):
    """Minimal reference persona for Fracktron Core."""

    name = "example"
    system_prompt = (
        "You are a witty, concise Twitch chat bot built on Fracktron Core. "
        "Keep every reply under 2 sentences and under 350 characters."
    )

    async def handle_command(self, message: StandardMessage) -> Any:
        text = message.text.strip()
        if not text.startswith("!"):
            return UNHANDLED

        parts = text.split(maxsplit=1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        if cmd == "!ping":
            return f"pong, @{message.username}!"

        if cmd == "!echo":
            return arg or "Usage: !echo <message>"

        if cmd == "!overlay":
            if not arg:
                return "Usage: !overlay <alert text>"
            await message.ctx.send_to_connector(
                "manager",
                make_send_to_stream(
                    target_channel=message.channel,
                    media_type="text",
                    text=arg[:200],
                    username=message.username,
                    duration_ms=5000,
                ),
            )
            return f"Sent alert to overlay for #{message.channel}."

        if cmd == "!help":
            return "Commands: !ping | !echo <text> | !overlay <text> | or @mention me to chat!"

        return UNHANDLED

    async def respond(self, message: StandardMessage) -> Any:
        """Respond conversationally when mentioned or triggered."""
        if not self._is_addressed(message):
            return IntentionalNoReply("not addressed")

        if self.llm is None or not self.llm.is_configured:
            return (
                f"Hey @{message.username}! Configure LLM_API_KEY (or a local "
                "Ollama/vLLM LLM_BASE_URL) in .env to enable AI replies."
            )

        messages: list[dict[str, str]] = [
            {"role": "system", "content": self.system_prompt}
        ]
        own = {u.lower() for u in self.bot_usernames}
        if message.bot_account:
            own.add(message.bot_account.lower())

        for speaker, content in message.conversation_history[-10:]:
            role = "assistant" if speaker.lower() in own else "user"
            formatted = content if role == "assistant" else f"{speaker}: {content}"
            messages.append({"role": role, "content": formatted})

        messages.append(
            {"role": "user", "content": f"{message.username}: {message.text}"}
        )

        try:
            reply = await self.llm.chat(messages)
        except Exception as exc:
            _log.error("LLM call failed: %s", exc)
            return "Sorry, my brain hit a snag — try again in a sec."

        reply = " ".join(reply.split())
        if len(reply) > MAX_TWITCH_LEN:
            reply = reply[: MAX_TWITCH_LEN - 1].rstrip() + "…"
        return reply or IntentionalNoReply("empty llm reply")

    def _is_addressed(self, message: StandardMessage) -> bool:
        """True if the user @mentioned the bot or used a configured trigger."""
        if message.metadata.get("addressed"):
            return True
        lower = message.text.lower()
        candidates = set(u.lower() for u in self.bot_usernames)
        if message.bot_account:
            candidates.add(message.bot_account.lower())
        return any(f"@{name}" in lower for name in candidates if name)
