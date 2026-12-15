"""The provider interface and the error type the router uses to decide on fallback."""

from __future__ import annotations

from typing import Protocol

import httpx

from ..schemas import ChatRequest, Completion


class ProviderError(Exception):
    """A failed call. `retryable` means another provider might succeed (timeouts, 429, 5xx)."""

    def __init__(self, message: str, *, retryable: bool, status: int | None = None):
        super().__init__(message)
        self.retryable = retryable
        self.status = status


class Provider(Protocol):
    name: str

    def enabled(self) -> bool: ...

    async def complete(self, model: str, request: ChatRequest, max_tokens: int) -> Completion: ...


def raise_for_status(provider: str, response: httpx.Response) -> None:
    if response.is_success:
        return
    retryable = response.status_code == 429 or response.status_code >= 500
    # Keep the provider's message short; never echo request content back.
    raise ProviderError(
        f"{provider} returned {response.status_code}", retryable=retryable, status=response.status_code
    )


async def post_json(client: httpx.AsyncClient, provider: str, url: str, **kwargs) -> dict:
    try:
        response = await client.post(url, **kwargs)
    except (httpx.TimeoutException, httpx.TransportError) as e:
        raise ProviderError(f"{provider} unreachable: {type(e).__name__}", retryable=True) from e
    raise_for_status(provider, response)
    return response.json()
