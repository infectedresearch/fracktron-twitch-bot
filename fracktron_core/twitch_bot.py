"""Core Twitch IRC connector powered by pyTwitchAPI + Redis pub/sub.

Pure I/O adapter:
  - Connects one or more Twitch bot accounts to configured channels
  - Automatically refreshes OAuth tokens (and persists updated tokens if
    ``token_file`` is configured)
  - Publishes incoming Twitch chat messages to ``brain:inbox``
  - Mirrors chat to ``connector:manager`` for live stream overlays
  - Subscribes to ``connector:twitch`` and sends replies / proactive messages
  - Exposes a lightweight local HTTP API (``GET /health``, ``POST /send_chat``)

Run standalone:
    python -m fracktron_core.twitch_bot
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

from aiohttp import web
from twitchAPI.chat import Chat, ChatMessage, EventData
from twitchAPI.oauth import refresh_access_token
from twitchAPI.twitch import Twitch
from twitchAPI.type import AuthScope, ChatEvent

from .config import AppConfig, BotAccountConfig, load_config
from .message_bus import CONNECTOR_TWITCH, MessageBus
from .protocol import (
    MSG_NO_RESPONSE,
    MSG_REPLY,
    MSG_SEND_MESSAGE,
    make_action_result,
    make_chat_broadcast,
    make_incoming,
)

_log = logging.getLogger("fracktron_core.twitch_bot")

REQUIRED_SCOPES = [AuthScope.CHAT_READ, AuthScope.CHAT_EDIT]


class TwitchBotInstance:
    """Manages one Twitch bot account's pyTwitchAPI connection and chat loop."""

    def __init__(
        self,
        *,
        bot_cfg: BotAccountConfig,
        client_id: str,
        client_secret: str,
        bus: MessageBus,
    ):
        self.cfg = bot_cfg
        self.client_id = client_id
        self.client_secret = client_secret
        self.bus = bus
        self.twitch: Twitch | None = None
        self.chat: Chat | None = None
        self._send_lock = asyncio.Lock()

    def _load_tokens(self) -> tuple[str, str]:
        access = self.cfg.access_token
        refresh = self.cfg.refresh_token
        if self.cfg.token_file:
            path = Path(self.cfg.token_file)
            if path.is_file():
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                    access = data.get("access_token") or access
                    refresh = data.get("refresh_token") or refresh
                except Exception as exc:
                    _log.warning("Failed reading token_file %s: %s", path, exc)
        return access, refresh

    def _save_tokens(self, access: str, refresh: str) -> None:
        if not self.cfg.token_file:
            return
        path = Path(self.cfg.token_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {"access_token": access, "refresh_token": refresh}, indent=2
            ),
            encoding="utf-8",
        )

    async def start(self) -> None:
        access, refresh = self._load_tokens()
        if not self.client_id or not self.client_secret:
            raise RuntimeError(
                "TWITCH_CLIENT_ID and TWITCH_CLIENT_SECRET are required."
            )
        if not access and refresh:
            access, refresh = await refresh_access_token(
                refresh, self.client_id, self.client_secret
            )
            self._save_tokens(access, refresh)
        if not access:
            raise RuntimeError(
                f"Bot '{self.cfg.name}' is missing access_token / refresh_token."
            )

        self.twitch = await Twitch(self.client_id, self.client_secret)
        self.twitch.user_auth_refresh_callback = self._on_token_refresh
        await self.twitch.set_user_authentication(
            access, REQUIRED_SCOPES, refresh
        )

        self.chat = await Chat(self.twitch)
        self.chat.register_event(ChatEvent.READY, self._on_ready)
        self.chat.register_event(ChatEvent.MESSAGE, self._on_message)
        self.chat.start()
        _log.info(
            "Started Twitch bot '%s' (persona=%s, channels=%s)",
            self.cfg.name,
            self.cfg.persona,
            self.cfg.channels,
        )

    async def stop(self) -> None:
        if self.chat is not None:
            self.chat.stop()
            self.chat = None
        if self.twitch is not None:
            await self.twitch.close()
            self.twitch = None

    async def _on_token_refresh(self, new_token: str, new_refresh: str) -> None:
        _log.info("Refreshed OAuth token for bot '%s'", self.cfg.name)
        self._save_tokens(new_token, new_refresh)

    async def _on_ready(self, ready_event: EventData) -> None:
        if self.cfg.channels:
            await ready_event.chat.join_room(self.cfg.channels)
            _log.info(
                "Bot '%s' joined channels: %s",
                self.cfg.name,
                ", ".join(self.cfg.channels),
            )

    def _is_addressed(self, text: str) -> bool:
        lower = text.strip().lower()
        for prefix in self.cfg.trigger_prefixes:
            if prefix and lower.startswith(prefix.lower()):
                return True
        if self.cfg.respond_to_mentions and self.cfg.name:
            if f"@{self.cfg.name.lower()}" in lower:
                return True
        return False

    async def _on_message(self, msg: ChatMessage) -> None:
        channel = msg.room.name.lstrip("#").lower()
        username = msg.user.name
        text = msg.text or ""
        user_id = getattr(msg.user, "id", None)
        message_id = getattr(msg, "id", None)

        metadata = {
            "addressed": self._is_addressed(text),
            "is_mod": bool(getattr(msg.user, "mod", False)),
            "is_subscriber": bool(getattr(msg.user, "subscriber", False)),
            "badges": dict(getattr(msg.user, "badges", None) or {}),
        }

        incoming = make_incoming(
            connector="twitch",
            platform="twitch",
            channel=channel,
            username=username,
            user_id=str(user_id) if user_id is not None else None,
            text=text,
            persona=self.cfg.persona,
            bot_account=self.cfg.name,
            message_id=str(message_id) if message_id else None,
            metadata=metadata,
        )
        await self.bus.publish_to_brain(incoming)

        # Mirror chat to the overlay manager so overlays can react to live chat.
        await self.bus.publish_to_connector(
            "manager",
            make_chat_broadcast(
                channel=channel,
                username=username,
                text=text,
                platform="twitch",
                user_id=str(user_id) if user_id is not None else None,
                metadata=metadata,
            ),
        )

    async def send_chat(
        self,
        channel: str,
        text: str,
        *,
        reply_parent_msg_id: str | None = None,
    ) -> None:
        if self.chat is None:
            raise RuntimeError(f"Bot '{self.cfg.name}' is not connected.")
        clean_channel = channel.lstrip("#").lower()
        clean_text = " ".join(str(text).split())[:500]
        if not clean_text:
            return
        async with self._send_lock:
            if reply_parent_msg_id:
                try:
                    await self.chat.send_raw_irc_message(
                        f"@reply-parent-msg-id={reply_parent_msg_id} "
                        f"PRIVMSG #{clean_channel} :{clean_text}"
                    )
                    return
                except Exception:
                    pass
            await self.chat.send_message(clean_channel, clean_text)


class TwitchConnector:
    """Supervises all configured TwitchBotInstances and bridges Redis."""

    def __init__(self, config: AppConfig, *, bus: MessageBus | None = None):
        self.config = config
        self.bus = bus or MessageBus(config.redis_url)
        self.bots: dict[str, TwitchBotInstance] = {}
        self._http_runner: web.AppRunner | None = None

    def _resolve_bot(self, bot_account: str | None) -> TwitchBotInstance | None:
        if bot_account and bot_account.lower() in self.bots:
            return self.bots[bot_account.lower()]
        return next(iter(self.bots.values()), None)

    async def handle_connector_action(self, payload: dict[str, Any]) -> None:
        """Handle one Brain -> Twitch action from ``connector:twitch``."""
        msg_type = payload.get("type")
        if msg_type == MSG_NO_RESPONSE:
            return

        if msg_type not in (MSG_REPLY, MSG_SEND_MESSAGE):
            return

        channel = str(payload.get("channel") or "").lstrip("#").lower()
        text = str(payload.get("text") or "").strip()
        bot_account = payload.get("bot_account")
        action_id = payload.get("action_id")
        reply_parent = payload.get("reply_parent_msg_id")

        bot = self._resolve_bot(bot_account)
        if bot is None or not channel or not text:
            if action_id:
                await self.bus.publish_action_result(
                    make_action_result(
                        action_id=str(action_id),
                        success=False,
                        error="missing bot, channel, or text",
                    )
                )
            return

        try:
            await bot.send_chat(
                channel, text, reply_parent_msg_id=reply_parent
            )
            if action_id:
                await self.bus.publish_action_result(
                    make_action_result(action_id=str(action_id), success=True)
                )
        except Exception as exc:
            _log.error("Failed to send Twitch message to #%s: %s", channel, exc)
            if action_id:
                await self.bus.publish_action_result(
                    make_action_result(
                        action_id=str(action_id),
                        success=False,
                        error=str(exc),
                    )
                )

    async def _start_http(self) -> None:
        app = web.Application()

        async def health(_request: web.Request) -> web.Response:
            return web.json_response(
                {"status": "ok", "bots": list(self.bots.keys())}
            )

        async def send_chat_handler(request: web.Request) -> web.Response:
            body = await request.json()
            channel = str(body.get("channel") or "")
            message = str(body.get("message") or "")
            bot_account = body.get("bot_account")
            bot = self._resolve_bot(bot_account)
            if bot is None or not channel or not message:
                return web.json_response(
                    {"ok": False, "error": "invalid channel/message/bot"},
                    status=400,
                )
            await bot.send_chat(channel, message)
            return web.json_response({"ok": True})

        app.router.add_get("/health", health)
        app.router.add_post("/send_chat", send_chat_handler)

        self._http_runner = web.AppRunner(app)
        await self._http_runner.setup()
        site = web.TCPSite(
            self._http_runner,
            self.config.twitch.http_host,
            self.config.twitch.http_port,
        )
        await site.start()
        _log.info(
            "Twitch connector HTTP listening on http://%s:%d",
            self.config.twitch.http_host,
            self.config.twitch.http_port,
        )

    async def run(self) -> None:
        await self.bus.connect()
        await self._start_http()

        if not self.config.twitch.bots:
            _log.warning(
                "No bots configured under twitch.bots in config.json; "
                "connector will stay idle."
            )

        for bot_cfg in self.config.twitch.bots:
            instance = TwitchBotInstance(
                bot_cfg=bot_cfg,
                client_id=self.config.twitch.client_id,
                client_secret=self.config.twitch.client_secret,
                bus=self.bus,
            )
            await instance.start()
            self.bots[bot_cfg.name.lower()] = instance

        try:
            async for _ch, payload in self.bus.subscribe(CONNECTOR_TWITCH):
                await self.handle_connector_action(payload)
        finally:
            for bot in self.bots.values():
                await bot.stop()
            if self._http_runner is not None:
                await self._http_runner.cleanup()
            await self.bus.close()


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    config = load_config()
    connector = TwitchConnector(config)
    await connector.run()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
