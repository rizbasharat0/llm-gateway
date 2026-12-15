"""Cheap token estimate used before the call, for rate limits and budget reservations."""

from __future__ import annotations

from .schemas import ChatMessage


def estimate_tokens(messages: list[ChatMessage]) -> int:
    # About 4 characters per token for English, plus a few tokens of overhead per message.
    # After the call the provider's real usage numbers replace this estimate.
    chars = sum(len(m.content) for m in messages)
    return chars // 4 + 4 * len(messages) + 1
