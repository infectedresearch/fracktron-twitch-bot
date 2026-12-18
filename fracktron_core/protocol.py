"""Protocol definitions for brain / connector / overlay communication.

All message types, constants, and JSON payload builders live here so
the brain, Twitch connector, overlay manager, and any custom connectors
speak the exact same wire format over Redis pub/sub.
"""

from __future__ import annotations

import time
import uuid
from typing import Any

# =========================================================================
#  Message type constants
# =========================================================================

# --- Connector -> Brain (published to brain:inbox) ---
MSG_INCOMING = "message"
MSG_CANCEL_REQUEST = "cancel_request"

# --- Brain -> Connector ---
MSG_REPLY = "reply"
MSG_NO_RESPONSE = "no_response"
MSG_SEND_MESSAGE = "send_message"

# --- Brain / Connector -> Overlay Manager (published to connector:manager) ---
MSG_SEND_TO_STREAM = "send_to_stream"
MSG_CHAT_BROADCAST = "chat_broadcast"
MSG_OVERLAY_STATUS = "overlay_status"

# --- Connector -> Brain (published to brain:action_results) ---
MSG_ACTION_RESULT = "action_result"


# =========================================================================
#  Payload builders
# =========================================================================


def make_incoming(
    *,
    connector: str,
    platform: str,
    channel: str,
    username: str,
    text: str,
    persona: str = "example",
    bot_account: str | None = None,
    user_id: str | None = None,
    message_id: str | None = None,
    parent_message_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a Connector -> Brain incoming chat message."""
    return {
        "type": MSG_INCOMING,
        "id": message_id or str(uuid.uuid4()),
        "ts": time.time(),
        "connector": connector,
        "platform": platform,
        "channel": channel.lstrip("#").lower(),
        "username": username,
        "user_id": user_id,
        "text": text,
        "persona": persona,
        "bot_account": bot_account,
        "parent_message_id": parent_message_id,
        "metadata": metadata or {},
    }


def make_reply(
    *,
    reply_to: str,
    channel: str,
    text: str,
    bot_account: str | None = None,
    persona: str | None = None,
    reply_parent_msg_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a Brain -> Connector reply to a specific incoming message."""
    payload: dict[str, Any] = {
        "type": MSG_REPLY,
        "reply_to": reply_to,
        "channel": channel.lstrip("#").lower(),
        "text": text,
        "bot_account": bot_account,
        "persona": persona,
        "ts": time.time(),
    }
    if reply_parent_msg_id:
        payload["reply_parent_msg_id"] = reply_parent_msg_id
    if metadata:
        payload["metadata"] = metadata
    return payload


def make_no_response(
    *,
    reply_to: str,
    channel: str,
    reason: str = "",
    bot_account: str | None = None,
) -> dict[str, Any]:
    """Tell a connector that the brain intentionally chose not to reply."""
    return {
        "type": MSG_NO_RESPONSE,
        "reply_to": reply_to,
        "channel": channel.lstrip("#").lower(),
        "reason": reason,
        "bot_account": bot_account,
        "ts": time.time(),
    }


def make_send_message(
    *,
    channel: str,
    text: str,
    bot_account: str | None = None,
    action_id: str | None = None,
) -> dict[str, Any]:
    """Build a proactive (unsolicited) message to send to a channel."""
    payload: dict[str, Any] = {
        "type": MSG_SEND_MESSAGE,
        "channel": channel.lstrip("#").lower(),
        "text": text,
        "bot_account": bot_account,
        "ts": time.time(),
    }
    if action_id:
        payload["action_id"] = action_id
    return payload


def make_send_to_stream(
    *,
    target_channel: str,
    media_type: str = "text",
    text: str = "",
    username: str = "",
    url: str | None = None,
    data: str | None = None,
    duration_ms: int = 5000,
    action_id: str | None = None,
) -> dict[str, Any]:
    """Build an alert/media event for the OBS browser-source overlay manager.

    ``media_type`` is one of ``"text"``, ``"image"``, or ``"audio"``.
    """
    payload: dict[str, Any] = {
        "type": MSG_SEND_TO_STREAM,
        "target_channel": target_channel.lstrip("#").lower(),
        "media_type": media_type,
        "text": text,
        "username": username,
        "duration_ms": int(duration_ms),
        "ts": time.time(),
    }
    if url:
        payload["url"] = url
    if data:
        payload["data"] = data
    if action_id:
        payload["action_id"] = action_id
    return payload


def make_chat_broadcast(
    *,
    channel: str,
    username: str,
    text: str,
    platform: str = "twitch",
    user_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Mirror a live chat message to the overlay manager."""
    return {
        "type": MSG_CHAT_BROADCAST,
        "target_channel": channel.lstrip("#").lower(),
        "channel": channel.lstrip("#").lower(),
        "platform": platform,
        "username": username,
        "user_id": user_id,
        "text": text,
        "metadata": metadata or {},
        "ts": time.time(),
    }


def make_action_result(
    *,
    action_id: str,
    success: bool,
    error: str | None = None,
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Report the outcome of a connector action back to the brain."""
    return {
        "type": MSG_ACTION_RESULT,
        "action_id": action_id,
        "success": bool(success),
        "error": error,
        "data": data or {},
        "ts": time.time(),
    }
