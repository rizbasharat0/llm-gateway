from __future__ import annotations

import os

import httpx

from ..config import ProviderConfig
from ..schemas import ChatRequest, Completion
from .base import post_json


class OllamaProvider:
    """A local model server. Enabled only when its base URL env var is set."""

    name = "ollama"

    def __init__(self, cfg: ProviderConfig, client: httpx.AsyncClient, name: str | None = None):
        self.name = name or self.name
        self._cfg = cfg
        self._client = client

    def _base_url(self) -> str:
        return os.environ.get(self._cfg.base_url_env or "", "") or ""

    def enabled(self) -> bool:
        return bool(self._base_url())

    async def complete(self, model: str, request: ChatRequest, max_tokens: int) -> Completion:
        body = {
            "model": model,
            "messages": [m.model_dump() for m in request.messages],
            "stream": False,
            "options": {
                "num_predict": max_tokens,
                **({"temperature": request.temperature} if request.temperature is not None else {}),
            },
        }
        data = await post_json(
            self._client, self.name, f"{self._base_url()}/api/chat", json=body, timeout=self._cfg.timeout_s
        )
        return Completion(
            content=data.get("message", {}).get("content", ""),
            input_tokens=data.get("prompt_eval_count", 0),
            output_tokens=data.get("eval_count", 0),
            finish_reason="length" if data.get("done_reason") == "length" else "stop",
        )
