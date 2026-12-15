import json

import httpx
import pytest
import respx

from gateway.config import ProviderConfig
from gateway.providers.anthropic import AnthropicProvider
from gateway.providers.base import ProviderError
from gateway.providers.ollama import OllamaProvider
from gateway.providers.openai import OpenAIProvider
from gateway.schemas import ChatRequest

REQ = ChatRequest(
    model="x",
    messages=[
        {"role": "system", "content": "Be brief."},
        {"role": "user", "content": "Hi"},
    ],
)


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("K_OPENAI", "sk-test")
    monkeypatch.setenv("K_ANTHROPIC", "ak-test")
    monkeypatch.setenv("OLLAMA_URL", "http://ollama.test")


@respx.mock
async def test_anthropic_moves_system_prompt_and_maps_the_response(env):
    route = respx.post("https://anthropic.test/v1/messages").respond(
        200,
        json={
            "content": [{"type": "text", "text": "Hello!"}],
            "usage": {"input_tokens": 12, "output_tokens": 3},
            "stop_reason": "max_tokens",
        },
    )
    async with httpx.AsyncClient() as http:
        p = AnthropicProvider(
            ProviderConfig(base_url="https://anthropic.test", api_key_env="K_ANTHROPIC"), http
        )
        out = await p.complete("claude-haiku-5-5", REQ, 50)
    sent = route.calls.last.request
    body = json.loads(sent.read())
    assert sent.headers["x-api-key"] == "ak-test"
    assert body["system"] == "Be brief."
    assert [m["role"] for m in body["messages"]] == ["user"]
    assert (out.content, out.input_tokens, out.output_tokens, out.finish_reason) == (
        "Hello!",
        12,
        3,
        "length",
    )


@respx.mock
async def test_openai_maps_usage(env):
    respx.post("https://openai.test/v1/chat/completions").respond(
        200,
        json={
            "choices": [{"message": {"content": "Yo"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 9, "completion_tokens": 1},
        },
    )
    async with httpx.AsyncClient() as http:
        p = OpenAIProvider(ProviderConfig(base_url="https://openai.test/v1", api_key_env="K_OPENAI"), http)
        out = await p.complete("gpt-4o-mini", REQ, 50)
    assert (out.content, out.input_tokens, out.output_tokens) == ("Yo", 9, 1)


@respx.mock
async def test_ollama_maps_eval_counts(env):
    respx.post("http://ollama.test/api/chat").respond(
        200,
        json={
            "message": {"content": "local"},
            "prompt_eval_count": 7,
            "eval_count": 2,
            "done_reason": "stop",
        },
    )
    async with httpx.AsyncClient() as http:
        p = OllamaProvider(ProviderConfig(base_url_env="OLLAMA_URL"), http)
        out = await p.complete("llama3.2", REQ, 50)
    assert (out.content, out.input_tokens, out.output_tokens) == ("local", 7, 2)


@pytest.mark.parametrize(
    "status, retryable", [(429, True), (500, True), (503, True), (400, False), (401, False)]
)
@respx.mock
async def test_status_codes_decide_whether_fallback_makes_sense(env, status, retryable):
    respx.post("https://openai.test/v1/chat/completions").respond(status, json={"error": "x"})
    async with httpx.AsyncClient() as http:
        p = OpenAIProvider(ProviderConfig(base_url="https://openai.test/v1", api_key_env="K_OPENAI"), http)
        with pytest.raises(ProviderError) as e:
            await p.complete("gpt-4o-mini", REQ, 50)
    assert e.value.retryable is retryable
    assert e.value.status == status


@respx.mock
async def test_timeouts_are_retryable(env):
    respx.post("https://openai.test/v1/chat/completions").mock(side_effect=httpx.ReadTimeout("slow"))
    async with httpx.AsyncClient() as http:
        p = OpenAIProvider(ProviderConfig(base_url="https://openai.test/v1", api_key_env="K_OPENAI"), http)
        with pytest.raises(ProviderError) as e:
            await p.complete("gpt-4o-mini", REQ, 50)
    assert e.value.retryable


def test_providers_without_credentials_are_disabled(monkeypatch):
    monkeypatch.delenv("K_OPENAI", raising=False)
    p = OpenAIProvider(ProviderConfig(api_key_env="K_OPENAI"), httpx.AsyncClient())
    assert not p.enabled()
