"""Settings from the environment, and the YAML file that describes providers, routes and teams."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    config_path: Path = Path("config/gateway.yaml")
    redis_url: str = "redis://localhost:6379/0"
    default_max_tokens: int = 512
    otel_exporter_otlp_endpoint: str | None = None
    service_name: str = "llm-gateway"


class ProviderConfig(BaseModel):
    # Which adapter to use. Defaults to the provider's name, so `openai:` needs no type,
    # while e.g. `flaky: {type: mock}` is a second, independently configured mock.
    type: Literal["openai", "anthropic", "ollama", "mock"] | None = None
    base_url: str | None = None
    base_url_env: str | None = None
    api_key_env: str | None = None
    timeout_s: float = 20
    latency_ms: int = 0
    failure_rate: float = Field(0.0, ge=0, le=1)


class Price(BaseModel):
    """USD per 1M tokens. Costs are computed in integer micro-dollars."""

    input: Decimal
    output: Decimal

    def cost_micro_usd(self, input_tokens: int, output_tokens: int) -> int:
        # tokens * (USD per 1M tokens) is exactly micro-USD. Round up: never under-charge.
        exact = input_tokens * self.input + output_tokens * self.output
        return int(exact.to_integral_value(rounding="ROUND_CEILING"))


class CircuitBreakerConfig(BaseModel):
    failure_threshold: int = 3
    cooldown_s: float = 30


class Team(BaseModel):
    name: str
    key_sha256: str
    monthly_budget_usd: Decimal
    requests_per_minute: int = Field(gt=0)
    tokens_per_minute: int = Field(gt=0)
    routes: list[str]

    @property
    def monthly_budget_micro_usd(self) -> int:
        return int(self.monthly_budget_usd * 1_000_000)


class GatewayConfig(BaseModel):
    providers: dict[str, ProviderConfig]
    models: dict[str, Price]
    routes: dict[str, list[str]]
    circuit_breaker: CircuitBreakerConfig = CircuitBreakerConfig()
    teams: list[Team]

    @field_validator("models")
    @classmethod
    def model_ids_have_provider(cls, models: dict[str, Price]) -> dict[str, Price]:
        for model_id in models:
            if "/" not in model_id:
                raise ValueError(f"model id {model_id!r} must look like 'provider/model'")
        return models

    @model_validator(mode="after")
    def references_exist(self) -> GatewayConfig:
        for name, provider in self.providers.items():
            if provider.type is None and name not in ("openai", "anthropic", "ollama", "mock"):
                raise ValueError(f"provider {name!r} needs a 'type' (openai, anthropic, ollama or mock)")
        for route, targets in self.routes.items():
            if not targets:
                raise ValueError(f"route {route!r} has no targets")
            for target in targets:
                if target not in self.models:
                    raise ValueError(f"route {route!r} uses {target!r}, which has no price in 'models'")
                if target.split("/", 1)[0] not in self.providers:
                    raise ValueError(f"route {route!r} uses unknown provider in {target!r}")
        for team in self.teams:
            for route in team.routes:
                if route not in self.routes:
                    raise ValueError(f"team {team.name!r} references unknown route {route!r}")
        return self


def load_config(path: Path) -> GatewayConfig:
    with path.open() as f:
        return GatewayConfig.model_validate(yaml.safe_load(f))
