# Architecture

Fracktron Core separates **platform I/O** from **bot intelligence** using a Redis pub/sub message bus.

```
                         Redis Pub/Sub
                      ┌────────────────┐
  twitch_bot.py ─────►│  brain:inbox   │─────► brain.py
  (custom connectors) │                │       (persona routing, LLM)
                      └────────────────┘
                               │
                 ┌─────────────┴─────────────┐
                 ▼                           ▼
         connector:twitch            connector:manager
                 │                           │
                 ▼                           ▼
           twitch_bot.py                manager.py
         (Twitch IRC chat)          (OBS Browser Source)
```

## Design Principles

1. **Connectors are pure I/O adapters.** `twitch_bot.py` handles Twitch OAuth, IRC room joins, reply-threading, and rate-limited sends. It contains no LLM prompts or bot logic.
2. **The Brain never touches platform APIs directly.** `brain.py` consumes `MSG_INCOMING` events from `brain:inbox`, routes them to a registered `Persona`, and publishes actions (`MSG_REPLY`, `MSG_SEND_MESSAGE`, `MSG_SEND_TO_STREAM`) back onto the bus.
3. **Personas are portable Python classes.** Subclass `Persona`, implement `handle_command()` and/or `respond()`, and trigger side effects via `message.ctx` (`BrainContext`).
4. **Action confirmations use request/reply futures.** Calling `await message.ctx.send_to_connector_and_wait("manager", action)` injects an `action_id` and resolves when the connector publishes a matching `MSG_ACTION_RESULT` on `brain:action_results`.
5. **Channel-scoped overlays.** `manager.py` routes `send_to_stream` events to OBS Browser Source sockets registered for `/?channel=<twitch_channel>`.

## Redis Channels

| Channel | Publisher | Subscriber | Purpose |
|---|---|---|---|
| `brain:inbox` | Connectors (`twitch_bot.py`, custom) | `brain.py` | Incoming chat messages (`MSG_INCOMING`) |
| `brain:action_results` | Connectors & Overlay Manager | `brain.py` | Action receipts (`MSG_ACTION_RESULT`) |
| `connector:twitch` | `brain.py` | `twitch_bot.py` | Replies and proactive Twitch chat sends |
| `connector:manager` | `brain.py`, `twitch_bot.py` | `manager.py` | Stream overlay alerts (`MSG_SEND_TO_STREAM`) and live chat mirrors (`MSG_CHAT_BROADCAST`) |

## Adding a Custom Connector

To add Discord, Kick, YouTube, or a web chat connector:

1. Register a connector name (optional — defaults to `connector:<name>`):
   ```python
   from fracktron_core.message_bus import register_connector
   register_connector("discord")
   ```
2. Publish incoming platform messages to `brain:inbox` using `make_incoming(connector="discord", platform="discord", ...)`.
3. Subscribe to `connector:discord` and handle `MSG_REPLY` / `MSG_SEND_MESSAGE` / `MSG_NO_RESPONSE`.
