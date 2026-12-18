"""Zero-dependency retro terminal UI for Fracktron Core.

Renders the ``[■_■] FRACKTRON CORE`` banner, animated Braille boot spinners,
and clean color-coded ``CHAT`` / ``SEND`` / ``OBS`` event lines.

Automatically degrades to clean plain-text output when stdout is not a TTY,
when ``NO_COLOR`` is set, or when ``plain=True`` (``--plain``) is passed.
"""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import TextIO

from . import __version__

SPINNER_FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")

# ANSI color codes
RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
PURPLE = "\033[38;5;141m"
CYAN = "\033[38;5;81m"
GREEN = "\033[38;5;78m"
YELLOW = "\033[38;5;221m"
RED = "\033[38;5;203m"
GRAY = "\033[38;5;244m"
WHITE = "\033[38;5;255m"


def _supports_color(stream: TextIO, plain: bool) -> bool:
    if plain or os.environ.get("NO_COLOR"):
        return False
    return bool(getattr(stream, "isatty", lambda: False)())


def render_banner(*, color: bool = False) -> str:
    """Return the retro ``[■_■] FRACKTRON CORE`` box banner."""
    inner_width = 58
    version_tag = f"v{__version__}"
    left_plain = f"  [■_■]   F R A C K T R O N   C O R E   {version_tag}"
    pad_title = " " * max(0, inner_width - len(left_plain))
    sub_plain = "          Twitch Bot • Redis Message Bus • OBS Overlay"
    pad_sub = " " * max(0, inner_width - len(sub_plain))
    top = f" ╔{'═' * inner_width}╗"
    bot = f" ╚{'═' * inner_width}╝"

    if not color:
        return "\n".join(
            [
                top,
                f" ║{left_plain}{pad_title}║",
                f" ║{sub_plain}{pad_sub}║",
                bot,
            ]
        )

    return "\n".join(
        [
            f"{PURPLE}{top}{RESET}",
            (
                f"{PURPLE} ║{RESET}"
                f"  {CYAN}{BOLD}[■_■]{RESET}   "
                f"{WHITE}{BOLD}F R A C K T R O N   C O R E{RESET}   "
                f"{YELLOW}{version_tag}{RESET}{pad_title}"
                f"{PURPLE}║{RESET}"
            ),
            (
                f"{PURPLE} ║{RESET}"
                f"{GRAY}{sub_plain}{pad_sub}{RESET}"
                f"{PURPLE}║{RESET}"
            ),
            f"{PURPLE}{bot}{RESET}",
        ]
    )


class TerminalUI:
    """Retro banner, animated boot spinners, and colorized event stream."""

    def __init__(
        self,
        *,
        stream: TextIO | None = None,
        plain: bool = False,
    ) -> None:
        self.stream: TextIO = stream or sys.stdout
        self.color = _supports_color(self.stream, plain)
        self.interactive = self.color

    def _now(self) -> str:
        return datetime.now().strftime("%H:%M:%S")

    def _write(self, text: str) -> None:
        self.stream.write(text)
        self.stream.flush()

    def print_banner(self) -> None:
        self._write("\n" + render_banner(color=self.color) + "\n\n")

    def print_divider(self) -> None:
        if self.color:
            self._write(f"\n {GRAY}{'─' * 60}{RESET}\n\n")
        else:
            self._write(f"\n {'-' * 60}\n\n")

    @asynccontextmanager
    async def step(self, label: str, detail: str = "") -> AsyncIterator[None]:
        """Display an animated spinner while a startup step runs."""
        padded = f"{label:<16}"
        done = asyncio.Event()
        spinner_task: asyncio.Task[None] | None = None

        async def _spin() -> None:
            idx = 0
            while not done.is_set():
                frame = SPINNER_FRAMES[idx % len(SPINNER_FRAMES)]
                idx += 1
                self._write(
                    f"\r  {PURPLE}{frame}{RESET} {WHITE}{padded}{RESET} "
                    f"{GRAY}{detail}{RESET}\033[K"
                )
                try:
                    await asyncio.wait_for(done.wait(), timeout=0.08)
                except TimeoutError:
                    pass

        if self.interactive:
            spinner_task = asyncio.create_task(_spin())

        try:
            yield
        except Exception as exc:
            done.set()
            if spinner_task is not None:
                await spinner_task
            if self.color:
                self._write(
                    f"\r  {RED}✗{RESET} {WHITE}{padded}{RESET} "
                    f"{RED}{exc}{RESET}\033[K\n"
                )
            else:
                self._write(f"  [FAIL] {padded} {exc}\n")
            raise
        else:
            done.set()
            if spinner_task is not None:
                await spinner_task
            if self.color:
                self._write(
                    f"\r  {GREEN}✓{RESET} {WHITE}{padded}{RESET} "
                    f"{CYAN}{detail}{RESET}\033[K\n"
                )
            else:
                self._write(f"  [OK]   {padded} {detail}\n")

    def log_chat(self, channel: str, username: str, text: str) -> None:
        ts = self._now()
        ch = f"#{channel.lstrip('#')}"
        if self.color:
            self._write(
                f" {GRAY}{ts}{RESET}  {CYAN}{BOLD}CHAT{RESET}  "
                f"{PURPLE}{ch}{RESET}  {WHITE}{BOLD}{username}{RESET}: {text}\n"
            )
        else:
            self._write(f" {ts}  CHAT  {ch}  {username}: {text}\n")

    def log_send(self, target: str, bot: str, text: str) -> None:
        ts = self._now()
        if self.color:
            self._write(
                f" {GRAY}{ts}{RESET}  {GREEN}{BOLD}SEND{RESET}  "
                f"{YELLOW}brain{RESET} {GRAY}->{RESET} {PURPLE}{target}{RESET}  "
                f"{GREEN}{bot}{RESET}: {text}\n"
            )
        else:
            self._write(f" {ts}  SEND  brain -> {target}  {bot}: {text}\n")

    def log_overlay(self, channel: str, summary: str) -> None:
        ts = self._now()
        ch = f"#{channel.lstrip('#')}"
        if self.color:
            self._write(
                f" {GRAY}{ts}{RESET}  {YELLOW}{BOLD}OBS {RESET}  "
                f"{PURPLE}{ch}{RESET}  {summary}\n"
            )
        else:
            self._write(f" {ts}  OBS   {ch}  {summary}\n")

    def log_info(self, tag: str, detail: str) -> None:
        ts = self._now()
        if self.color:
            self._write(
                f" {GRAY}{ts}{RESET}  {GRAY}{tag:<4}{RESET}  {detail}\n"
            )
        else:
            self._write(f" {ts}  {tag:<4}  {detail}\n")
