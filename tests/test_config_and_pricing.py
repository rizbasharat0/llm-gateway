from decimal import Decimal

import pytest
from pydantic import ValidationError

from gateway.config import GatewayConfig, Price
from gateway.schemas import ChatMessage
from gateway.tokens import estimate_tokens


def test_cost_is_integer_micro_dollars_rounded_up():
    price = Price(input=Decimal("0.15"), output=Decimal("0.60"))
    # 1000 * 0.15 + 500 * 0.60 = 450 micro-USD exactly
    assert price.cost_micro_usd(1000, 500) == 450
    # 1 * 0.15 = 0.15 micro-USD -> rounds up to 1, never down to 0
    assert price.cost_micro_usd(1, 0) == 1
    assert Price(input=0, output=0).cost_micro_usd(10_000, 10_000) == 0


def test_token_estimate_grows_with_text():
    short = estimate_tokens([ChatMessage(role="user", content="hi")])
    long = estimate_tokens([ChatMessage(role="user", content="hi " * 400)])
    assert 0 < short < long
    assert long >= 300


BASE = {
    "providers": {"mock": {}},
    "models": {"mock/echo": {"input": 0, "output": 0}},
    "routes": {"r": ["mock/echo"]},
    "teams": [
        {
            "name": "t",
            "key_sha256": "x",
            "monthly_budget_usd": 1,
            "requests_per_minute": 1,
            "tokens_per_minute": 1,
            "routes": ["r"],
        }
    ],
}


def test_valid_config_loads():
    assert GatewayConfig.model_validate(BASE).routes["r"] == ["mock/echo"]


@pytest.mark.parametrize(
    "patch, message",
    [
        ({"routes": {"r": ["mock/missing"]}}, "has no price"),
        ({"routes": {"r": []}}, "has no targets"),
        ({"models": {"echo": {"input": 0, "output": 0}}, "routes": {"r": ["echo"]}}, "provider/model"),
        ({"teams": [{**BASE["teams"][0], "routes": ["nope"]}]}, "unknown route"),
        ({"providers": {"mock": {}, "backup": {}}}, "needs a 'type'"),
    ],
)
def test_bad_config_is_rejected_at_startup(patch, message):
    with pytest.raises(ValidationError, match=message):
        GatewayConfig.model_validate({**BASE, **patch})
