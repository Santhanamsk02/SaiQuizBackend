import json
import time
from typing import AsyncIterator

import httpx

from app.services.llm_gateway.base import (
    BaseLLMAdapter,
    LLMKeyConfig,
    LLMProviderError,
    LLMRequest,
    LLMResponse,
)


def _to_gemini_payload(request: LLMRequest) -> dict:
    system_parts = [m.content for m in request.messages if m.role == "system"]
    contents = []
    for m in request.messages:
        if m.role == "system":
            continue
        role = "model" if m.role == "assistant" else "user"
        contents.append({"role": role, "parts": [{"text": m.content}]})

    payload = {
        "contents": contents,
        "generationConfig": {
            "maxOutputTokens": request.max_tokens,
            "temperature": request.temperature,
        },
    }
    if system_parts:
        payload["systemInstruction"] = {"parts": [{"text": "\n\n".join(system_parts)}]}
    return payload


def _raise_gemini_status(resp: httpx.Response, body_text: str) -> None:
    code = resp.status_code
    low = (body_text or "").lower()
    is_daily = "quota" in low or "daily" in low
    retry_after = None
    ra_raw = resp.headers.get("retry-after")
    if ra_raw:
        try:
            retry_after = max(1.0, float(ra_raw))
        except ValueError:
            retry_after = None
    if code in (401, 403):
        raise LLMProviderError(f"Gemini auth failed ({code})", status_code=code, is_auth_error=True)
    if code == 429 or is_daily:
        raise LLMProviderError(
            f"Gemini rate/quota ({code})",
            status_code=code,
            retry_after_seconds=retry_after,
            is_daily_quota=is_daily,
        )
    if code == 400:
        raise LLMProviderError("Gemini invalid request (400)", status_code=code, is_user_error=True)
    if code >= 500:
        raise LLMProviderError(f"Gemini server error ({code})", status_code=code)
    raise LLMProviderError(f"Gemini unexpected status ({code})", status_code=code)


class GeminiAdapter(BaseLLMAdapter):
    """Google Gemini REST adapter (supports standard and SSE streaming)."""

    def _base(self, key_cfg: LLMKeyConfig) -> str:
        return (key_cfg.base_url or "https://generativelanguage.googleapis.com/v1beta").rstrip("/")

    async def complete(self, key_cfg: LLMKeyConfig, request: LLMRequest) -> LLMResponse:
        t0 = time.perf_counter()
        url = f"{self._base(key_cfg)}/models/{key_cfg.model}:generateContent"
        try:
            async with httpx.AsyncClient(timeout=request.timeout_seconds) as client:
                resp = await client.post(
                    url,
                    params={"key": key_cfg.api_key},
                    json=_to_gemini_payload(request),
                )
        except httpx.TimeoutException as exc:
            raise LLMProviderError("Gemini timeout", is_timeout=True) from exc
        except httpx.HTTPError as exc:
            raise LLMProviderError(f"Gemini network error: {exc.__class__.__name__}") from exc

        if resp.status_code >= 400:
            _raise_gemini_status(resp, resp.text)

        data = resp.json()
        text = ""
        candidates = data.get("candidates") or []
        if candidates:
            parts = (candidates[0].get("content") or {}).get("parts") or []
            text = "".join(p.get("text", "") for p in parts)
        return LLMResponse(
            text=text,
            provider=key_cfg.provider,
            model=key_cfg.model,
            key_slot=key_cfg.slot,
            latency_ms=int((time.perf_counter() - t0) * 1000),
        )

    async def stream(self, key_cfg: LLMKeyConfig, request: LLMRequest) -> AsyncIterator[str]:
        url = f"{self._base(key_cfg)}/models/{key_cfg.model}:streamGenerateContent"
        try:
            async with httpx.AsyncClient(timeout=request.timeout_seconds) as client:
                async with client.stream(
                    "POST",
                    url,
                    params={"key": key_cfg.api_key, "alt": "sse"},
                    json=_to_gemini_payload(request),
                ) as resp:
                    if resp.status_code >= 400:
                        body = (await resp.aread()).decode("utf-8", errors="ignore")
                        _raise_gemini_status(resp, body)
                    async for line in resp.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        chunk = line[5:].strip()
                        try:
                            obj = json.loads(chunk)
                        except json.JSONDecodeError:
                            continue
                        candidates = obj.get("candidates") or []
                        if candidates:
                            parts = (candidates[0].get("content") or {}).get("parts") or []
                            for p in parts:
                                t = p.get("text")
                                if t:
                                    yield t
        except httpx.TimeoutException as exc:
            raise LLMProviderError("Gemini stream timeout", is_timeout=True) from exc
        except httpx.HTTPError as exc:
            raise LLMProviderError(f"Gemini stream error: {exc.__class__.__name__}") from exc
