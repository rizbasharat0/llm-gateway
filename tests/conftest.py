import os
from pathlib import Path

import httpx
import pytest
from redis.asyncio import Redis

from gateway.config import Settings, load_config
from gateway.main import build_components, create_app

CONFIG = Path(__file__).parent / "gateway.test.yaml"
ALPHA = {"Authorization": "Bearer test-key-alpha"}
LIMITED = {"Authorization": "Bearer test-key-limited"}


@pytest.fixture
async def redis():
    # Real Redis; DB 15 so tests never touch a dev instance on DB 0.
    client = Redis.from_url(
        os.environ.get("TEST_REDIS_URL", "redis://localhost:6379/15"), decode_responses=True
    )
    await client.flushdb()
    yield client
    await client.flushdb()
    await client.aclose()


@pytest.fixture
async def gateway(redis, monkeypatch):
    """The app wired to the test config. Real providers are off unless a test sets their key."""
    for var in ("TEST_OPENAI_KEY", "TEST_ANTHROPIC_KEY", "TEST_OLLAMA_URL"):
        monkeypatch.delenv(var, raising=False)
    settings = Settings(config_path=CONFIG, default_max_tokens=64)
    async with httpx.AsyncClient() as http:
        components = build_components(settings, load_config(CONFIG), redis, http)
        app = create_app(settings, components)
        app.state.c = components
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://gateway") as client:
            client.components = components  # tests reach into providers/breaker through this
            yield client


def chat(model="chat-fast", text="Hello there", **extra):
    return {"model": model, "messages": [{"role": "user", "content": text}], **extra}
