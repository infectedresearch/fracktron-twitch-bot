# AGENTS.md — Guide for AI Coding Agents

This repository (**Fracktron Core** / `fracktron-twitch-bot`) is designed to be forked, cloned, and adapted by humans and AI coding agents into any custom Twitch bot, multi-bot setup, or interactive OBS stream overlay.

Read this file first before making edits.

---

## 1. Architecture & Core Invariants

```
Twitch IRC ──► twitch_bot.py ──► Redis (brain:inbox) ──► brain.py ──► Persona
                                                              │
                   ┌──────────────────────────────────────────┴──────────┐
                   ▼                                                     ▼
        Redis (connector:twitch)                              Redis (connector:manager)
                   │                                                     │
                   ▼                                                     ▼
             twitch_bot.py                                          manager.py
           (sends Twitch chat)                                (OBS Browser Source WS)
```

Keep these invariants intact when extending the repo:

1. **Connectors are pure I/O adapters.** Never put LLM prompts, game state, or command logic inside `fracktron_core/twitch_bot.py`.
2. **Personas never touch platform APIs directly.** A `Persona` receives a `StandardMessage` and triggers side effects only through `message.ctx` (`BrainContext`) — e.g. `await message.ctx.send_to_connector("manager", ...)` or `await message.ctx.send_to_connector("twitch", ...)`.
3. **All inter-process payloads live in `fracktron_core/protocol.py`.** Whenever you add a new message or overlay event type, define its constant and builder helper in `protocol.py`.
4. **Always scope overlay events to a channel.** Set `target_channel` (lowercase, no leading `#`) on every `manager`-bound action so multi-channel OBS overlays stay isolated.
5. **Never reply to the bot's own messages.** Keep `Persona.should_respond()` filtering `bot_usernames` and `message.bot_account` to prevent infinite chat loops.
6. **Respect Twitch chat limits.** Keep outbound Twitch replies single-line and under 500 characters (aim for `<= 450`).
7. **Never commit secrets.** `.env`, `config.json`, and `runtime/*tokens*.json` are gitignored — only update `.env.example` and `config.example.json` when adding new config fields.

---

## 2. File Map

| File | Responsibility |
|---|---|
| `fracktron_core/config.py` | Loads `config.json` + `.env` / environment variables into typed dataclasses |
| `fracktron_core/protocol.py` | Wire message type constants (`MSG_*`) and JSON payload builders (`make_*`) |
| `fracktron_core/message_bus.py` | Async Redis pub/sub wrapper with publish retry and auto-reconnecting subscriptions |
| `fracktron_core/llm.py` | Async OpenAI-compatible `/chat/completions` client (OpenAI, OpenRouter, xAI, Ollama, vLLM) |
| `fracktron_core/personas/base.py` | `Persona`, `StandardMessage`, `BrainContext`, `RedisBrainContext`, `UNHANDLED`, `IntentionalNoReply` |
| `fracktron_core/personas/example.py` | Reference persona (`!ping`, `!echo`, `!overlay`, `!help`, `@mention` LLM chat) |
| `fracktron_core/brain.py` | Subscribes to `brain:inbox` + `brain:action_results`, manages rolling history, dispatches personas |
| `fracktron_core/twitch_bot.py` | Multi-bot `pyTwitchAPI` Twitch IRC connector + OAuth refresh + HTTP `/health` & `/send_chat` |
| `fracktron_core/manager.py` | OBS Browser Source HTTP + WebSocket server subscribed to `connector:manager` |
| `fracktron_core/overlay/index.html` | Self-contained OBS Browser Source UI (transparent background, alert queue, text/image/audio) |
| `fracktron_core/runner.py` | Single-command local runner (`fracktron-core` / `python -m fracktron_core.runner`) |
| `tests/test_core.py` | Offline unit tests using `FakeBus`, `FakeLLM`, and `FakeWebSocket` |

---

## 3. Common Adaptation Recipes

### Recipe A: Build a Custom Persona (Most Common)
1. Create `fracktron_core/personas/<name>.py` subclassing `Persona`:
   - Set `name = "<name>"` and `system_prompt = "..."`.
   - Implement `handle_command(self, message: StandardMessage)` for `!commands` (return `UNHANDLED` if not a command you handle).
   - Implement `respond(self, message: StandardMessage)` for conversational / AI replies (return `IntentionalNoReply("reason")` or `None` to stay silent).
   - Optionally override `on_passive_message(self, message: StandardMessage)` to observe every chat message (e.g. counters, trivia answers, hype meters, keyword triggers).
2. Export it in `fracktron_core/personas/__init__.py`.
3. Register it in `Brain.__init__()` in `fracktron_core/brain.py` (or pass `personas={...}` when instantiating `Brain`).
4. Update `config.example.json` (and the user's `config.json`) to set `"persona": "<name>"`.
5. Add unit tests in `tests/` using `FakeBus` and `FakeLLM` (no Twitch or Redis required!).

### Recipe B: Add a New OBS Overlay Effect / Widget
1. Add a new payload helper or `media_type` in `fracktron_core/protocol.py` (or reuse `make_send_to_stream` with a new `media_type` such as `"confetti"`, `"poll"`, `"soundboard"`, or `"ticker"`).
2. If you added a new `MSG_*` type, handle it in `OverlayManager.handle_manager_action()` in `fracktron_core/manager.py`.
3. Render the new event in `fracktron_core/overlay/index.html` inside `ws.onmessage`.
4. Trigger it from a persona via `await message.ctx.send_to_connector("manager", ...)`.
5. If the persona needs confirmation that an OBS browser source actually received it, use `await message.ctx.send_to_connector_and_wait("manager", ...)`.

### Recipe C: Add Persistence (SQLite / Redis State)
- For lightweight bot state (points, quotes, leaderboard, cooldowns, trivia scores), add a small `fracktron_core/store.py` using `sqlite3` (or `aiosqlite`) writing to `runtime/bot.db` (already gitignored).
- Pass the store into your `Persona.__init__(self, llm=..., store=...)` so tests can pass an in-memory `:memory:` DB.

### Recipe D: Add Another Platform Connector (Discord, Kick, YouTube, Web Chat)
1. Call `register_connector("<platform>")` from `fracktron_core/message_bus.py`.
2. Create `fracktron_core/<platform>_bot.py` that:
   - Publishes incoming messages via `bus.publish_to_brain(make_incoming(connector="<platform>", platform="<platform>", ...))`
   - Subscribes to `connector:<platform>` and handles `MSG_REPLY`, `MSG_SEND_MESSAGE`, and `MSG_NO_RESPONSE`.
3. Optionally wire it into `fracktron_core/runner.py`.

### Recipe E: Connect a Local LLM (Ollama / vLLM / llama.cpp)
No code changes needed — set in `.env`:
```env
LLM_BASE_URL=http://127.0.0.1:11434/v1
LLM_MODEL=llama3.2
LLM_API_KEY=
```
`LLMClient.is_configured` automatically allows keyless requests to `localhost` / `127.0.0.1`.

---

## 4. Development & Verification Commands

Run these after every change before finishing:

```bash
# Install / sync dependencies
uv sync

# Run unit tests (fast, offline — no Redis or Twitch credentials needed)
uv run pytest -v

# Lint
uv run ruff check fracktron_core tests
```

### Testing Without Live Twitch
- Use `FakeBus`, `FakeLLM`, and `FakeWebSocket` (see `tests/test_core.py`) to test full end-to-end routing: `MSG_INCOMING` -> `Brain` -> `Persona` -> `MSG_REPLY` / `MSG_SEND_TO_STREAM` -> `OverlayManager`.
- To preview the OBS overlay locally with Redis running, start `python -m fracktron_core.manager`, open `http://127.0.0.1:8088/?channel=test` in a browser, and publish a test `send_to_stream` JSON message to `connector:manager` via `redis-cli`.

---

## 5. Checklist Before Committing Changes

- [ ] `uv run pytest -v` passes
- [ ] `uv run ruff check fracktron_core tests` passes
- [ ] No real tokens, API keys, or personal `.env` / `config.json` files are staged (`git status`)
- [ ] New commands or config keys are documented in `README.md`, `config.example.json`, and `.env.example`
