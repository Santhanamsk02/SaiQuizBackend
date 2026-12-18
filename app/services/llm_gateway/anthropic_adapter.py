import time

import httpx

from app.services.llm_gateway.base import (
    BaseLLMAdapter,
    LLMKeyConfig,
    LLMProviderError,
    LLMRequest,
    LLMResponse,
)


class AnthropicAdapter(BaseLLMAdapter):
    """Anthropic Messages API adapter (extensible slot for future keys)."""

    def _endpoint(self, key_cfg: LLMKeyConfig) -> str:
        base = (key_cfg.base_url or "https://api.anthropic.com/v1").rstrip("/")
        if base.endswith("/messages"):
            return base
        return f"{base}/messages"

    async def complete(self, key_cfg: LLMKeyConfig, request: LLMRequest) -> LLMResponse:
        t0 = time.perf_counter()
        system_text = "\n\n".join(m.content for m in request.messages if m.role == "system")
        msgs = [
            {"role": m.role, "content": m.content}
            for m in request.messages
            if m.role in ("user", "assistant")
        ]
        payload = {
            "model": key_cfg.model,
            "max_tokens": request.max_tokens,
            "temperature": request.temperature,
            "messages": msgs,
        }
        if system_text:
            payload["system"] = system_text

        try:
            async with httpx.AsyncClient(timeout=request.timeout_seconds) as client:
                resp = await client.post(
                    self._endpoint(key_cfg),
                    headers={
                        "x-api-key": key_cfg.api_key,
                        "anthropic-version": "2023-06-01",
                        "content-type": "application/json",
                    },
                    json=payload,
                )
        except httpx.TimeoutException as exc:
            raise LLMProviderError("Anthropic timeout", is_timeout=True) from exc
        except httpx.HTTPError as exc:
            raise LLMProviderError(f"Anthropic network error: {exc.__class__.__name__}") from exc

        if resp.status_code in (401, 403):
            raise LLMProviderError(f"Anthropic auth failed ({resp.status_code})", status_code=resp.status_code, is_auth_error=True)
        if resp.status_code == 429:
            raise LLMProviderError("Anthropic rate limit (429)", status_code=429)
        if resp.status_code == 400:
            raise LLMProviderError("Anthropic invalid request (400)", status_code=400, is_user_error=True)
        if resp.status_code >= 500:
            raise LLMProviderError(f"Anthropic server error ({resp.status_code})", status_code=resp.status_code)
        if resp.status_code >= 400:
            raise LLMProviderError(f"Anthropic error ({resp.status_code})", status_code=resp.status_code)

        data = resp.json()
        blocks = data.get("content") or []
        text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
        return LLMResponse(
            text=text,
            provider=key_cfg.provider,
            model=key_cfg.model,
            key_slot=key_cfg.slot,
            latency_ms=int((time.perf_counter() - t0) * 1000),
        )
