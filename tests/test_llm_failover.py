import asyncio
import pytest

from app.services.llm_gateway.base import (
    BaseLLMAdapter,
    LLMKeyConfig,
    LLMMessage,
    LLMProviderError,
    LLMRequest,
    LLMResponse,
)
from app.services.llm_gateway.gateway import AllKeysExhaustedError, LLMGateway
from app.services.llm_gateway.key_manager import KeyManager
from app.services.singaari_sanitizer import contains_emoji, sanitize_singaari_text


class FakeAdapter(BaseLLMAdapter):
    def __init__(self, behaviors):
        self.behaviors = behaviors
        self.calls = []

    async def complete(self, key_cfg: LLMKeyConfig, request: LLMRequest) -> LLMResponse:
        self.calls.append(key_cfg.slot)
        action = self.behaviors[key_cfg.slot]
        if isinstance(action, Exception):
            raise action
        return LLMResponse(
            text=action,
            provider=key_cfg.provider,
            model=key_cfg.model,
            key_slot=key_cfg.slot,
            latency_ms=12,
        )


def _make_keys():
    return [
        LLMKeyConfig(slot=1, provider="fake", api_key="key-one-1111", model="m1", label="Key1"),
        LLMKeyConfig(slot=2, provider="fake", api_key="key-two-2222", model="m2", label="Key2"),
        LLMKeyConfig(slot=3, provider="fake", api_key="key-three-3333", model="m3", label="Key3"),
    ]


def test_failover_429_then_401_then_200():
    km = KeyManager(keys=_make_keys(), strategy="priority")
    gw = LLMGateway(key_manager=km)
    fake = FakeAdapter({
        1: LLMProviderError("Rate limit (429)", status_code=429, retry_after_seconds=60),
        2: LLMProviderError("Invalid key (401)", status_code=401, is_auth_error=True),
        3: "As an AI language model, nice job! Let's solve this together :)",
    })
    gw.register_adapter("fake", fake)

    req = LLMRequest(messages=[LLMMessage(role="user", content="help")])
    resp = asyncio.run(gw.complete(req))

    assert fake.calls == [1, 2, 3]
    assert resp.key_slot == 3
    # Sanitizer strips robotic phrase and emoticon
    assert "as an ai" not in resp.text.lower()
    assert ":)" not in resp.text
    assert not contains_emoji(resp.text)

    snap = {k["slot"]: k for k in km.get_status_snapshot()}
    assert snap[1]["status"] == "cooling_down"
    assert snap[1]["last_error_code"] == 429
    assert snap[1]["masked_key"] == "***1111"
    assert snap[2]["status"] == "disabled"
    assert snap[2]["last_error_code"] == 401
    assert snap[3]["status"] == "healthy"
    assert snap[3]["success_count"] == 1

    # Second call skips key 1 (cooling down) and key 2 (disabled) directly to key 3
    fake.calls.clear()
    resp2 = asyncio.run(gw.complete(req))
    assert fake.calls == [3]
    assert resp2.key_slot == 3


def test_user_error_400_does_not_retry():
    km = KeyManager(keys=_make_keys(), strategy="priority")
    gw = LLMGateway(key_manager=km)
    fake = FakeAdapter({
        1: LLMProviderError("Bad request (400)", status_code=400, is_user_error=True),
        2: "Should not run",
        3: "Should not run",
    })
    gw.register_adapter("fake", fake)

    with pytest.raises(LLMProviderError) as exc_info:
        asyncio.run(gw.complete(LLMRequest(messages=[LLMMessage(role="user", content="x")])))
    assert exc_info.value.status_code == 400
    assert fake.calls == [1]


def test_all_keys_exhausted_raises():
    km = KeyManager(keys=_make_keys()[:2], strategy="priority")
    gw = LLMGateway(key_manager=km)
    fake = FakeAdapter({
        1: LLMProviderError("Server error (503)", status_code=503),
        2: LLMProviderError("Timeout", is_timeout=True),
    })
    gw.register_adapter("fake", fake)

    with pytest.raises(AllKeysExhaustedError):
        asyncio.run(gw.complete(LLMRequest(messages=[LLMMessage(role="user", content="x")])))


def test_sanitizer_strips_emojis_and_emoticons():
    dirty = "Great job \U0001F389\U0001F525 Keep going :) <3 ```java\n// a <3 b\n```"
    clean = sanitize_singaari_text(dirty)
    assert not contains_emoji(clean)
    assert ":)" not in clean
    assert "```java\n// a <3 b\n```" in clean
