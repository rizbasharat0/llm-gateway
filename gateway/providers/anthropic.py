from __future__ import annotations

import os

import httpx

from ..config import ProviderConfig
from ..schemas import ChatRequest, Completion
from .base import post_json

STOP_REASONS = {"end_turn": "stop", "stop_sequence": "stop", "max_tokens": "length"}


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, cfg: ProviderConfig, client: httpx.AsyncClient, name: str | None = None):
        self.name = name or self.name
        self._cfg = cfg
        self._client = client

    def _key(self) -> str:
        return os.environ.get(self._cfg.api_key_env or "", "")

    def enabled(self) -> bool:
        return bool(self._key())

    async def complete(self, model: str, request: ChatRequest, max_tokens: int) -> Completion:
        # The Messages API takes system prompts as a separate field, not as a message.
        system = "\n\n".join(m.content for m in request.messages if m.role == "system")
        body = {
            "model": model,
            "max_tokens": max_tokens,
            "messages": [
                {"role": m.role, "content": m.content} for m in request.messages if m.role != "system"
            ],
            **({"system": system} if system else {}),
            **({"temperature": request.temperature} if request.temperature is not None else {}),
        }
        data = await post_json(
            self._client,
            self.name,
            f"{self._cfg.base_url}/v1/messages",
            json=body,
            headers={"x-api-key": self._key(), "anthropic-version": "2023-06-01"},
            timeout=self._cfg.timeout_s,
        )
        text = "".join(
            block.get("text", "") for block in data.get("content", []) if block.get("type") == "text"
        )
        usage = data.get("usage", {})
        return Completion(
            content=text,
            input_tokens=usage.get("input_tokens", 0),
            output_tokens=usage.get("output_tokens", 0),
            finish_reason=STOP_REASONS.get(data.get("stop_reason", ""), "stop"),
        )
