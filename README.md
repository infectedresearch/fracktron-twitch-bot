# Fracktron Core

```text
 ╔══════════════════════════════════════════════════════════╗
 ║  [■_■]   F R A C K T R O N   C O R E   v0.1.0            ║
 ║          Twitch Bot • Redis Message Bus • OBS Overlay    ║
 ╚══════════════════════════════════════════════════════════╝
```

**Fracktron Core** is the open-source foundation of the Fracktron Twitch bot ecosystem: a modular, Redis-backed architecture for building multi-account Twitch bots, custom AI personas, and OBS stream overlays.

It gives you the core plumbing — **Twitch connector**, **Redis pub/sub message bus**, **persona router / SDK**, **OpenAI-compatible LLM client**, and a **barebones OBS overlay manager** — so you can build whatever Twitch bot you want without starting from scratch.

![Fracktron Core running in terminal](assets/terminal-demo.png)

## Features

- **Decoupled Brain / Connector architecture** over Redis pub/sub (`brain:inbox` -> `connector:twitch` / `connector:manager`)
- **Multi-bot, multi-channel Twitch connector** powered by `pyTwitchAPI` with automatic OAuth token refresh and reply-threading
- **Clean Persona SDK** (`Persona`, `StandardMessage`, `BrainContext`) — drop in custom commands, LLM logic, or passive listeners without touching Twitch IRC
- **Bring-your-own LLM** — works with any OpenAI-compatible `/v1/chat/completions` endpoint (OpenAI, OpenRouter, xAI, Ollama, vLLM)
- **Barebones OBS Browser Source Overlay** (`manager.py` + `overlay/index.html`) with channel-scoped WebSocket alerts (`!overlay <text>`)
- **Run together or split into microservices** — use `fracktron-core` for local dev or run `brain`, `twitch_bot`, and `manager` as independent processes

## Prerequisites

- Python **3.11+**
- A running **Redis** server (e.g., `redis-server` or `docker run -p 6379:6379 redis:7`)
- A **Twitch Developer App** (`Client ID` + `Client Secret`) and a bot OAuth token with `chat:read` and `chat:edit` scopes
- *(Optional)* An OpenAI-compatible API key or local Ollama/vLLM server for AI replies

## Quickstart

```bash
git clone https://github.com/infectedresearch/fracktron-twitch-bot.git
cd fracktron-twitch-bot

# Install dependencies (using uv or pip)
uv sync
# or: python -m venv .venv && source .venv/bin/activate && pip install -e ".[dev]"

# Create your local config & env files
cp config.example.json config.json
cp .env.example .env
```

Edit `config.json` with your bot username and Twitch channel(s), and fill in `.env` with your Twitch credentials and LLM key.

Start everything in one terminal (with the retro boot spinners & colorized event stream):

```bash
uv run fracktron-core
# or: python -m fracktron_core.runner
```

Want to preview the terminal UI before setting up Redis or Twitch credentials? Run:

```bash
uv run fracktron-core --demo
```

*(Pass `--plain` for plain uncolored logs; colors and spinners also auto-disable when stdout is not a TTY or `NO_COLOR=1` is set.)*

Or run each process independently (recommended for production):

```bash
python -m fracktron_core.brain
python -m fracktron_core.twitch_bot
python -m fracktron_core.manager
```

### Add the OBS Overlay

In OBS, add a **Browser Source** pointing to:

```
http://127.0.0.1:8088/?channel=your_twitch_channel
```

Then type `!overlay hello stream!` in your Twitch chat to test an on-screen alert.

## Built-in Example Persona Commands

| Command | Behavior |
|---|---|
| `!ping` | Replies `pong, @user!` |
| `!echo <text>` | Echoes `<text>` back to chat |
| `!overlay <text>` | Pushes an alert card to the OBS Browser Source for that channel |
| `!help` | Lists available commands |
| `@bot_name <message>` | Sends a conversational LLM reply using recent channel history |

## Building Your Own Persona

Subclass `Persona` and register it with `Brain`:

```python
from fracktron_core.brain import Brain
from fracktron_core.config import load_config
from fracktron_core.personas import Persona, StandardMessage, UNHANDLED
from fracktron_core.protocol import make_send_to_stream


class MyCustomPersona(Persona):
    name = "my_bot"
    system_prompt = "You are a chaotic sci-fi ship computer in Twitch chat."

    async def handle_command(self, message: StandardMessage):
        if message.text.strip().lower() == "!hype":
            await message.ctx.send_to_connector(
                "manager",
                make_send_to_stream(
                    target_channel=message.channel,
                    media_type="text",
                    text="HYPE DETECTED!",
                    username=message.username,
                ),
            )
            return "Engines at maximum hype!"
        return UNHANDLED

    async def respond(self, message: StandardMessage):
        if not message.metadata.get("addressed"):
            return None
        return await self.llm.chat(
            [
                {"role": "system", "content": self.system_prompt},
                {"role": "user", "content": f"{message.username}: {message.text}"},
            ]
        )


config = load_config()
brain = Brain(config)
brain.register_persona(MyCustomPersona(llm=brain.llm))
```

Then set `"persona": "my_bot"` for your bot in `config.json`.

## Customize with an AI Coding Agent

This repo includes [AGENTS.md](AGENTS.md) (and [CLAUDE.md](CLAUDE.md)) with the full architecture invariants, file map, and step-by-step adaptation recipes so AI coding agents can turn this starter into your own bot right away.

Try cloning the repo and prompting your agent with something like:
- *"Read AGENTS.md and create a new persona called `trivia` that runs a Twitch chat trivia game with a SQLite leaderboard and shows winners on the OBS overlay."*
- *"Read AGENTS.md and build a custom co-host persona with a pirate personality, a `!roast @user` command, and a sound alert command for OBS."*
- *"Read AGENTS.md and add a Discord connector that shares the same brain and personas as Twitch."*

## Running Tests

```bash
uv run pytest
```

## Architecture

See [ARCHITECTURE.md](ARCHITECTURE.md) for the Redis channel layout, protocol overview, and guide to adding new platform connectors.

## License

MIT — see [LICENSE](LICENSE).
