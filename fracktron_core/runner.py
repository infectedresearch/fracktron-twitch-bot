"""Single-command local runner for Brain + Twitch Connector + Overlay Manager.

For production deployments you can run each process independently
(``python -m fracktron_core.brain``, ``python -m fracktron_core.twitch_bot``,
``python -m fracktron_core.manager``). For local development, this runner
starts all enabled services together with the retro Fracktron terminal UI.

Try the offline preview without Redis or Twitch credentials:
    fracktron-core --demo
"""

from __future__ import annotations

import argparse
import asyncio
import logging

from .brain import Brain
from .config import load_config
from .manager import OverlayManager
from .message_bus import MessageBus
from .terminal_ui import TerminalUI
from .twitch_bot import TwitchConnector

_log = logging.getLogger("fracktron_core.runner")


async def run_demo(ui: TerminalUI) -> None:
    """Offline preview of the boot spinners and live event stream."""
    ui.print_banner()

    async with ui.step("Redis bus", "redis://localhost:6379/0"):
        await asyncio.sleep(0.35)
    async with ui.step("Brain", "persona: example"):
        await asyncio.sleep(0.35)
    async with ui.step("Twitch IRC", "frackbot -> #your_channel"):
        await asyncio.sleep(0.45)
    async with ui.step(
        "OBS Overlay", "http://127.0.0.1:8088/?channel=your_channel"
    ):
        await asyncio.sleep(0.35)

    ui.print_divider()
    ui.log_overlay("your_channel", "OBS Browser Source connected (total=1)")
    await asyncio.sleep(0.4)

    ui.log_chat("your_channel", "viewer42", "!ping")
    await asyncio.sleep(0.25)
    ui.log_send("twitch", "frackbot", "pong, @viewer42!")
    await asyncio.sleep(0.6)

    ui.log_chat("your_channel", "hypecat", "!overlay LET'S GOOO!")
    await asyncio.sleep(0.25)
    ui.log_overlay("your_channel", 'send_to_stream "LET\'S GOOO!" (delivered=1)')
    ui.log_send("twitch", "frackbot", "Sent alert to overlay for #your_channel.")
    await asyncio.sleep(0.6)

    ui.log_chat("your_channel", "dev_dan", "@frackbot how does this bot work?")
    await asyncio.sleep(0.45)
    ui.log_send(
        "twitch",
        "frackbot",
        "Redis pub/sub splits Twitch I/O from the brain so you can swap personas cleanly!",
    )
    ui.print_divider()
    ui.log_info("DEMO", "Preview complete. Configure .env + config.json and run `fracktron-core`.")


async def run_all(*, plain: bool = False) -> None:
    config = load_config()
    ui = TerminalUI(plain=plain)
    ui.print_banner()

    # Verify Redis connectivity up front with an animated boot step.
    async with ui.step("Redis bus", config.redis_url):
        probe_bus = MessageBus(config.redis_url)
        await probe_bus.connect()
        await probe_bus.close()

    brain = Brain(config, ui=ui)
    personas = ", ".join(brain._personas.keys())
    async with ui.step("Brain", f"persona: {personas}"):
        await asyncio.sleep(0.1)

    twitch = TwitchConnector(config)
    bot_summary = (
        ", ".join(
            f"{b.name} -> #{','.join(b.channels)}" for b in config.twitch.bots
        )
        if config.twitch.bots
        else "idle (no bots configured in config.json)"
    )
    async with ui.step("Twitch IRC", bot_summary):
        await asyncio.sleep(0.1)

    services = [
        ("brain", brain.run()),
        ("twitch_bot", twitch.run()),
    ]
    if config.overlay.enabled:
        manager = OverlayManager(config, ui=ui)
        overlay_url = (
            f"http://{config.overlay.host}:{config.overlay.http_port}"
            "/?channel=<your_channel>"
        )
        async with ui.step("OBS Overlay", overlay_url):
            await asyncio.sleep(0.1)
        services.append(("manager", manager.run()))

    ui.print_divider()
    ui.log_info("LIVE", "Listening for Twitch chat events (Ctrl+C to stop)")

    tasks = [asyncio.create_task(coro, name=name) for name, coro in services]
    try:
        await asyncio.gather(*tasks)
    except asyncio.CancelledError:
        pass
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fracktron-core",
        description="Run the Fracktron Core Twitch bot, brain, and OBS overlay.",
    )
    parser.add_argument(
        "--plain",
        action="store_true",
        help="Disable ANSI colors and spinners (auto-disabled when not a TTY).",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Run a short offline terminal preview without Redis or Twitch credentials.",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    # Keep third-party loggers quiet while the retro UI is active.
    logging.basicConfig(
        level=logging.INFO if args.plain else logging.WARNING,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    try:
        if args.demo:
            asyncio.run(run_demo(TerminalUI(plain=args.plain)))
        else:
            asyncio.run(run_all(plain=args.plain))
    except KeyboardInterrupt:
        print("\n Shutting down Fracktron Core.")


if __name__ == "__main__":
    main()
