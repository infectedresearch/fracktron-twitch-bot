"""Configuration loader for Fracktron Core.

Loads ``config.json`` (or the path in ``FRACKTRON_CONFIG``) and overlays
environment variables so secrets can stay in ``.env`` / the environment.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class BotAccountConfig:
    """Configuration for a single Twitch bot account."""

    name: str
    persona: str = "example"
    channels: list[str] = field(default_factory=list)
    access_token: str = ""
    refresh_token: str = ""
    token_file: str = ""
    trigger_prefixes: list[str] = field(default_factory=list)
    respond_to_mentions: bool = True


@dataclass
class TwitchConfig:
    client_id: str = ""
    client_secret: str = ""
    http_host: str = "127.0.0.1"
    http_port: int = 8081
    bots: list[BotAccountConfig] = field(default_factory=list)


@dataclass
class LLMConfig:
    base_url: str = "https://api.openai.com/v1"
    api_key: str = ""
    model: str = "gpt-4o-mini"
    timeout_seconds: float = 30.0
    max_tokens: int = 250
    temperature: float = 0.8


@dataclass
class OverlayConfig:
    enabled: bool = True
    host: str = "127.0.0.1"
    http_port: int = 8088
    ws_port: int = 8001


@dataclass
class AppConfig:
    redis_url: str = "redis://localhost:6379/0"
    history_limit: int = 20
    twitch: TwitchConfig = field(default_factory=TwitchConfig)
    llm: LLMConfig = field(default_factory=LLMConfig)
    overlay: OverlayConfig = field(default_factory=OverlayConfig)
    raw: dict[str, Any] = field(default_factory=dict)


def _load_dotenv_if_present(path: Path) -> None:
    """Lightweight .env loader (no external dependency required)."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def load_config(config_path: str | Path | None = None) -> AppConfig:
    """Load configuration from JSON + environment variables."""
    _load_dotenv_if_present(Path(".env"))

    resolved_path = Path(
        config_path or os.environ.get("FRACKTRON_CONFIG", "config.json")
    )
    data: dict[str, Any] = {}
    if resolved_path.is_file():
        data = json.loads(resolved_path.read_text(encoding="utf-8"))

    redis_url = os.environ.get(
        "REDIS_URL", data.get("redis_url", "redis://localhost:6379/0")
    )
    history_limit = int(
        os.environ.get("FRACKTRON_HISTORY_LIMIT", data.get("history_limit", 20))
    )

    twitch_raw = data.get("twitch", {})
    bots: list[BotAccountConfig] = []
    for bot_raw in twitch_raw.get("bots", []):
        env_prefix = f"TWITCH_BOT_{str(bot_raw.get('name', '')).upper()}"
        bots.append(
            BotAccountConfig(
                name=str(bot_raw.get("name", "")).strip(),
                persona=str(bot_raw.get("persona", "example")).strip(),
                channels=[
                    c.lstrip("#").lower()
                    for c in bot_raw.get("channels", [])
                    if str(c).strip()
                ],
                access_token=os.environ.get(
                    f"{env_prefix}_ACCESS_TOKEN",
                    bot_raw.get("access_token", ""),
                ),
                refresh_token=os.environ.get(
                    f"{env_prefix}_REFRESH_TOKEN",
                    bot_raw.get("refresh_token", ""),
                ),
                token_file=str(bot_raw.get("token_file", "")),
                trigger_prefixes=list(bot_raw.get("trigger_prefixes", [])),
                respond_to_mentions=bool(
                    bot_raw.get("respond_to_mentions", True)
                ),
            )
        )

    twitch_cfg = TwitchConfig(
        client_id=os.environ.get(
            "TWITCH_CLIENT_ID", twitch_raw.get("client_id", "")
        ),
        client_secret=os.environ.get(
            "TWITCH_CLIENT_SECRET", twitch_raw.get("client_secret", "")
        ),
        http_host=os.environ.get(
            "TWITCH_HTTP_HOST", twitch_raw.get("http_host", "127.0.0.1")
        ),
        http_port=int(
            os.environ.get("TWITCH_HTTP_PORT", twitch_raw.get("http_port", 8081))
        ),
        bots=bots,
    )

    llm_raw = data.get("llm", {})
    llm_cfg = LLMConfig(
        base_url=os.environ.get(
            "LLM_BASE_URL",
            llm_raw.get("base_url", "https://api.openai.com/v1"),
        ),
        api_key=os.environ.get("LLM_API_KEY", llm_raw.get("api_key", "")),
        model=os.environ.get("LLM_MODEL", llm_raw.get("model", "gpt-4o-mini")),
        timeout_seconds=float(
            os.environ.get(
                "LLM_TIMEOUT_SECONDS", llm_raw.get("timeout_seconds", 30.0)
            )
        ),
        max_tokens=int(
            os.environ.get("LLM_MAX_TOKENS", llm_raw.get("max_tokens", 250))
        ),
        temperature=float(
            os.environ.get("LLM_TEMPERATURE", llm_raw.get("temperature", 0.8))
        ),
    )

    overlay_raw = data.get("overlay", {})
    overlay_cfg = OverlayConfig(
        enabled=bool(overlay_raw.get("enabled", True)),
        host=os.environ.get("OVERLAY_HOST", overlay_raw.get("host", "127.0.0.1")),
        http_port=int(
            os.environ.get(
                "OVERLAY_HTTP_PORT", overlay_raw.get("http_port", 8088)
            )
        ),
        ws_port=int(
            os.environ.get("OVERLAY_WS_PORT", overlay_raw.get("ws_port", 8001))
        ),
    )

    return AppConfig(
        redis_url=redis_url,
        history_limit=history_limit,
        twitch=twitch_cfg,
        llm=llm_cfg,
        overlay=overlay_cfg,
        raw=data,
    )
