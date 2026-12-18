"""Barebones OBS Browser Source overlay manager.

Subscribes to ``connector:manager`` on Redis and pushes channel-scoped
overlay events (``send_to_stream`` and ``chat_broadcast``) to connected
OBS Browser Source WebSocket clients.

Add as an OBS Browser Source:
    http://127.0.0.1:8088/?channel=your_channel

Run standalone:
    python -m fracktron_core.manager
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import websockets
from aiohttp import web
from websockets.asyncio.server import ServerConnection, serve

from .config import AppConfig, load_config
from .message_bus import CONNECTOR_MANAGER, MessageBus
from .protocol import (
    MSG_CHAT_BROADCAST,
    MSG_OVERLAY_STATUS,
    MSG_SEND_TO_STREAM,
    make_action_result,
)

_log = logging.getLogger("fracktron_core.manager")

OVERLAY_HTML_PATH = Path(__file__).parent / "overlay" / "index.html"


class OverlayManager:
    """Minimal HTTP + WebSocket overlay server bridged to Redis."""

    def __init__(
        self,
        config: AppConfig,
        *,
        bus: MessageBus | None = None,
        ui: Any | None = None,
    ):
        self.config = config
        self.bus = bus or MessageBus(config.redis_url)
        self.ui = ui
        # Map normalized channel name -> set of connected WS clients.
        self._clients: dict[str, set[ServerConnection]] = defaultdict(set)
        self._http_runner: web.AppRunner | None = None

    def _extract_channel(self, request_path: str) -> str:
        parsed = urlparse(request_path)
        params = parse_qs(parsed.query)
        ch = (params.get("channel") or ["default"])[0]
        return ch.lstrip("#").lower() or "default"

    async def _ws_handler(self, websocket: ServerConnection) -> None:
        path = getattr(getattr(websocket, "request", None), "path", "/")
        channel = self._extract_channel(path)
        self._clients[channel].add(websocket)
        _log.info(
            "Overlay client connected for #%s (total=%d)",
            channel,
            len(self._clients[channel]),
        )
        if self.ui is not None:
            self.ui.log_overlay(
                channel,
                f"OBS Browser Source connected (total={len(self._clients[channel])})",
            )
        try:
            await websocket.send(
                json.dumps({"type": "hello", "channel": channel})
            )
            async for _ in websocket:
                # Overlay clients are receive-only in the barebones manager.
                pass
        except websockets.ConnectionClosed:
            pass
        finally:
            self._clients[channel].discard(websocket)
            if not self._clients[channel]:
                self._clients.pop(channel, None)
            _log.info("Overlay client disconnected for #%s", channel)

    async def broadcast_to_channel(
        self, target_channel: str, payload: dict[str, Any]
    ) -> int:
        """Send a JSON event to all WebSocket clients subscribed to *target_channel*."""
        key = target_channel.lstrip("#").lower()
        targets: set[ServerConnection] = set()
        if key in self._clients:
            targets.update(self._clients[key])
        if key == "*" or not key:
            for sockets in self._clients.values():
                targets.update(sockets)

        if not targets:
            return 0

        encoded = json.dumps(payload, ensure_ascii=False)
        delivered = 0
        for ws in list(targets):
            try:
                await ws.send(encoded)
                delivered += 1
            except Exception:
                pass
        return delivered

    async def handle_manager_action(self, payload: dict[str, Any]) -> None:
        """Handle one event received from ``connector:manager``."""
        msg_type = payload.get("type")
        target = str(
            payload.get("target_channel") or payload.get("channel") or ""
        ).lstrip("#").lower()
        action_id = payload.get("action_id")

        if msg_type == MSG_OVERLAY_STATUS:
            count = len(self._clients.get(target, set()))
            if action_id:
                await self.bus.publish_action_result(
                    make_action_result(
                        action_id=str(action_id),
                        success=True,
                        data={"channel": target, "connected_clients": count},
                    )
                )
            return

        if msg_type in (MSG_SEND_TO_STREAM, MSG_CHAT_BROADCAST):
            delivered = await self.broadcast_to_channel(target, payload)
            if msg_type == MSG_SEND_TO_STREAM and self.ui is not None:
                summary = payload.get("text") or payload.get("media_type", "alert")
                self.ui.log_overlay(
                    target or "all",
                    f'send_to_stream "{summary}" (delivered={delivered})',
                )
            if action_id:
                await self.bus.publish_action_result(
                    make_action_result(
                        action_id=str(action_id),
                        success=delivered > 0,
                        data={"delivered": delivered, "channel": target},
                    )
                )

    async def _start_http(self) -> None:
        app = web.Application()

        async def index(_request: web.Request) -> web.Response:
            html = OVERLAY_HTML_PATH.read_text(encoding="utf-8")
            html = html.replace(
                "__WS_PORT__", str(self.config.overlay.ws_port)
            )
            return web.Response(text=html, content_type="text/html")

        async def health(_request: web.Request) -> web.Response:
            return web.json_response(
                {
                    "status": "ok",
                    "channels": {
                        ch: len(socks) for ch, socks in self._clients.items()
                    },
                }
            )

        app.router.add_get("/", index)
        app.router.add_get("/health", health)

        self._http_runner = web.AppRunner(app)
        await self._http_runner.setup()
        site = web.TCPSite(
            self._http_runner,
            self.config.overlay.host,
            self.config.overlay.http_port,
        )
        await site.start()
        _log.info(
            "Overlay HTTP serving at http://%s:%d/?channel=<your_channel>",
            self.config.overlay.host,
            self.config.overlay.http_port,
        )

    async def run(self) -> None:
        await self.bus.connect()
        await self._start_http()

        async with serve(
            self._ws_handler,
            self.config.overlay.host,
            self.config.overlay.ws_port,
        ):
            _log.info(
                "Overlay WebSocket listening on ws://%s:%d",
                self.config.overlay.host,
                self.config.overlay.ws_port,
            )
            try:
                async for _ch, payload in self.bus.subscribe(CONNECTOR_MANAGER):
                    await self.handle_manager_action(payload)
            finally:
                if self._http_runner is not None:
                    await self._http_runner.cleanup()
                await self.bus.close()


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    config = load_config()
    manager = OverlayManager(config)
    await manager.run()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
