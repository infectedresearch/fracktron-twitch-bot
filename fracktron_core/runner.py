"""Single-command local runner for Brain + Twitch Connector + Overlay Manager.

For production deployments you can run each process independently
(``python -m fracktron_core.brain``, ``python -m fracktron_core.twitch_bot``,
``python -m fracktron_core.manager``). For local development, this runner
starts all enabled services together in one terminal.
"""

from __future__ import annotations

import asyncio
import logging

from .brain import Brain
from .config import load_config
from .manager import OverlayManager
from .twitch_bot import TwitchConnector

_log = logging.getLogger("fracktron_core.runner")


async def run_all() -> None:
    config = load_config()
    services = [
        ("brain", Brain(config).run()),
        ("twitch_bot", TwitchConnector(config).run()),
    ]
    if config.overlay.enabled:
        services.append(("manager", OverlayManager(config).run()))

    _log.info(
        "Starting Fracktron Core services: %s",
        ", ".join(name for name, _ in services),
    )
    tasks = [asyncio.create_task(coro, name=name) for name, coro in services]
    try:
        await asyncio.gather(*tasks)
    except asyncio.CancelledError:
        pass
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    try:
        asyncio.run(run_all())
    except KeyboardInterrupt:
        _log.info("Shutting down Fracktron Core.")


if __name__ == "__main__":
    main()
