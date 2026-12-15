from __future__ import annotations

import os

import httpx

from ..config import ProviderConfig
from ..schemas import ChatRequest, Completion
from .base import post_json


class OpenAIProvider:
    name = "openai"

    def __init__(self, cfg: ProviderConfig, client: httpx.AsyncClient, name: str | None = None):
        self.name = name or self.name
        self._cfg = cfg
        self._client = client

    def _key(self) -> str:
        return os.environ.get(self._cfg.api_key_env or "", "")

    def enabled(self) -> bool:
        return bool(self._key())

    async def complete(self, model: str, request: ChatRequest, max_tokens: int) -> Completion:
        body = {
            "model": model,
            "messages": [m.model_dump() for m in request.messages],
            "max_tokens": max_tokens,
            **({"temperature": request.temperature} if request.temperature is not None else {}),
        }
        data = await post_json(
            self._client,
            self.name,
            f"{self._cfg.base_url}/chat/completions",
            json=body,
            headers={"authorization": f"Bearer {self._key()}"},
            timeout=self._cfg.timeout_s,
        )
        choice = data["choices"][0]
        usage = data.get("usage", {})
        return Completion(
            content=choice["message"]["content"] or "",
            input_tokens=usage.get("prompt_tokens", 0),
            output_tokens=usage.get("completion_tokens", 0),
            finish_reason=choice.get("finish_reason") or "stop",
        )
