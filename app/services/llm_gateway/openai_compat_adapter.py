import json
import time
from typing import AsyncIterator, Optional

import httpx

from app.services.llm_gateway.base import (
    BaseLLMAdapter,
    LLMKeyConfig,
    LLMProviderError,
    LLMRequest,
    LLMResponse,
)


def _parse_retry_after(headers: httpx.Headers) -> Optional[float]:
    raw = headers.get("retry-after") or headers.get("Retry-After")
    if not raw:
        return None
    try:
        return max(1.0, float(raw))
    except ValueError:
        return None


def _raise_for_status(resp: httpx.Response, body_text: str) -> None:
    code = resp.status_code
    low = (body_text or "").lower()
    retry_after = _parse_retry_after(resp.headers)
    is_daily = "daily" in low or "per day" in low or "quota exceeded" in low or "insufficient_quota" in low
    if code in (401, 403):
        raise LLMProviderError(
            f"Authentication failed ({code})",
            status_code=code,
            is_auth_error=True,
        )
    if code == 429 or code == 402 or is_daily:
        raise LLMProviderError(
            f"Rate limit or quota reached ({code})",
            status_code=code,
            retry_after_seconds=retry_after,
            is_daily_quota=is_daily or code == 402,
        )
    if code == 400 or code == 422:
        raise LLMProviderError(
            f"Invalid request ({code})",
            status_code=code,
            is_user_error=True,
        )
    if code >= 500:
        raise LLMProviderError(
            f"Provider server error ({code})",
            status_code=code,
            retry_after_seconds=retry_after,
        )
    raise LLMProviderError(f"Unexpected status ({code})", status_code=code)


class OpenAICompatAdapter(BaseLLMAdapter):
    """Covers Groq, Cerebras, Mistral, OpenRouter, Together, and OpenAI-compatible APIs."""

    def _endpoint(self, key_cfg: LLMKeyConfig) -> str:
        base = (key_cfg.base_url or "https://api.openai.com/v1").rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return f"{base}/chat/completions"

    def _headers(self, key_cfg: LLMKeyConfig) -> dict:
        return {
            "Authorization": f"Bearer {key_cfg.api_key}",
            "Content-Type": "application/json",
        }

    def _payload(self, key_cfg: LLMKeyConfig, request: LLMRequest, stream: bool) -> dict:
        return {
            "model": key_cfg.model,
            "messages": [{"role": m.role, "content": m.content} for m in request.messages],
            "max_tokens": request.max_tokens,
            "temperature": request.temperature,
            "stream": stream,
        }

    async def complete(self, key_cfg: LLMKeyConfig, request: LLMRequest) -> LLMResponse:
        t0 = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=request.timeout_seconds) as client:
                resp = await client.post(
                    self._endpoint(key_cfg),
                    headers=self._headers(key_cfg),
                    json=self._payload(key_cfg, request, stream=False),
                )
        except httpx.TimeoutException as exc:
            raise LLMProviderError("Provider timeout", is_timeout=True) from exc
        except httpx.HTTPError as exc:
            raise LLMProviderError(f"Network error: {exc.__class__.__name__}") from exc

        if resp.status_code >= 400:
            _raise_for_status(resp, resp.text)

        data = resp.json()
        choices = data.get("choices") or []
        text = ""
        if choices:
            text = (choices[0].get("message") or {}).get("content") or ""
        return LLMResponse(
            text=text,
            provider=key_cfg.provider,
            model=key_cfg.model,
            key_slot=key_cfg.slot,
            latency_ms=int((time.perf_counter() - t0) * 1000),
        )

    async def stream(self, key_cfg: LLMKeyConfig, request: LLMRequest) -> AsyncIterator[str]:
        try:
            async with httpx.AsyncClient(timeout=request.timeout_seconds) as client:
                async with client.stream(
                    "POST",
                    self._endpoint(key_cfg),
                    headers=self._headers(key_cfg),
                    json=self._payload(key_cfg, request, stream=True),
                ) as resp:
                    if resp.status_code >= 400:
                        body = (await resp.aread()).decode("utf-8", errors="ignore")
                        _raise_for_status(resp, body)
                    async for line in resp.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        chunk = line[5:].strip()
                        if chunk == "[DONE]":
                            break
                        try:
                            obj = json.loads(chunk)
                        except json.JSONDecodeError:
                            continue
                        choices = obj.get("choices") or []
                        if choices:
                            delta = (choices[0].get("delta") or {}).get("content")
                            if delta:
                                yield delta
        except httpx.TimeoutException as exc:
            raise LLMProviderError("Provider stream timeout", is_timeout=True) from exc
        except httpx.HTTPError as exc:
            raise LLMProviderError(f"Stream network error: {exc.__class__.__name__}") from exc
