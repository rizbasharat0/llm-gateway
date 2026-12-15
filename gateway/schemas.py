"""Request/response shapes. The public API follows OpenAI's chat completions format."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class ChatMessage(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: str = Field(max_length=200_000)


class ChatRequest(BaseModel):
    model: str = Field(description="A route name such as 'chat-fast'")
    messages: list[ChatMessage] = Field(min_length=1, max_length=200)
    max_tokens: int | None = Field(default=None, gt=0, le=32_000)
    temperature: float | None = Field(default=None, ge=0, le=2)


class Completion(BaseModel):
    """What every provider adapter returns, whatever the provider's own format."""

    content: str
    input_tokens: int
    output_tokens: int
    finish_reason: str = "stop"
