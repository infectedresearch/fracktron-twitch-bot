"""Minimal async OpenAI-compatible LLM client.

Works out of the box with OpenAI, OpenRouter, xAI, Ollama, vLLM, or any
provider exposing ``POST /chat/completions``.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from .config import LLMConfig

_log = logging.getLogger("fracktron_core.llm")


class LLMClient:
    """Thin async client for OpenAI-compatible chat completions."""

    def __init__(self, config: LLMConfig):
        self.config = config
        self._client: httpx.AsyncClient | None = None

    @property
    def is_configured(self) -> bool:
        """True when a model and either an API key or local base URL exist."""
        if not self.config.model:
            return False
        if self.config.api_key:
            return True
        # Local servers (Ollama / vLLM / llama.cpp) don't require an API key.
        lower = self.config.base_url.lower()
        return any(
            host in lower for host in ("localhost", "127.0.0.1", "0.0.0.0")
        )

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            headers = {"Content-Type": "application/json"}
            if self.config.api_key:
                headers["Authorization"] = f"Bearer {self.config.api_key}"
            self._client = httpx.AsyncClient(
                base_url=self.config.base_url.rstrip("/"),
                headers=headers,
                timeout=self.config.timeout_seconds,
            )
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def chat(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
    ) -> str:
        """Run a chat completion and return the assistant's text."""
        payload: dict[str, Any] = {
            "model": model or self.config.model,
            "messages": messages,
            "max_tokens": max_tokens or self.config.max_tokens,
            "temperature": (
                self.config.temperature if temperature is None else temperature
            ),
        }
        client = self._get_client()
        resp = await client.post("/chat/completions", json=payload)
        resp.raise_for_status()
        data = resp.json()
        choices = data.get("choices") or []
        if not choices:
            return ""
        content = choices[0].get("message", {}).get("content", "")
        return str(content).strip()
