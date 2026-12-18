import hashlib
import logging
import time
from collections import defaultdict, deque
from typing import AsyncIterator, Deque, Dict, Optional, Tuple

from app.services.llm_gateway.anthropic_adapter import AnthropicAdapter
from app.services.llm_gateway.base import (
    BaseLLMAdapter,
    LLMProviderError,
    LLMRequest,
    LLMResponse,
)
from app.services.llm_gateway.gemini_adapter import GeminiAdapter
from app.services.llm_gateway.key_manager import KeyManager
from app.services.singaari_sanitizer import sanitize_singaari_text

logger = logging.getLogger("singaari.llm_gateway")

TOTAL_TIMEOUT_BUDGET_SEC = 15.0
USER_RATE_LIMIT_PER_MIN = 20
GLOBAL_RATE_LIMIT_PER_MIN = 180
CACHE_TTL_SEC = 600.0


class AllKeysExhaustedError(Exception):
    pass


class RateLimitExceededError(Exception):
    pass


class LLMGateway:
    def __init__(self, key_manager: Optional[KeyManager] = None):
        self.key_manager = key_manager or KeyManager.from_env()
        self._adapters: Dict[str, BaseLLMAdapter] = {
            "openai_compat": OpenAICompatAdapterLazy(),
            "gemini": GeminiAdapter(),
            "anthropic": AnthropicAdapter(),
        }
        self._user_hits: Dict[int, Deque[float]] = defaultdict(deque)
        self._global_hits: Deque[float] = deque()
        self._cache: Dict[str, Tuple[float, LLMResponse]] = {}

    def register_adapter(self, name: str, adapter: BaseLLMAdapter) -> None:
        self._adapters[name] = adapter

    def check_rate_limit(self, user_id: int) -> None:
        now = time.time()
        window_start = now - 60.0

        uh = self._user_hits[user_id]
        while uh and uh[0] < window_start:
            uh.popleft()
        if len(uh) >= USER_RATE_LIMIT_PER_MIN:
            raise RateLimitExceededError("Too many messages in a minute. Take a quick breather and try again.")

        while self._global_hits and self._global_hits[0] < window_start:
            self._global_hits.popleft()
        if len(self._global_hits) >= GLOBAL_RATE_LIMIT_PER_MIN:
            raise RateLimitExceededError("Singaari is busy right now. Please try again in a moment.")

        uh.append(now)
        self._global_hits.append(now)

    def _cache_key(self, language: str, user_text: str) -> str:
        norm = f"{language}::{user_text.strip().lower()}"
        return hashlib.sha256(norm.encode("utf-8")).hexdigest()

    def get_cached_faq(self, language: str, user_text: str) -> Optional[LLMResponse]:
        if len(user_text.strip()) > 120:
            return None
        ck = self._cache_key(language, user_text)
        hit = self._cache.get(ck)
        if not hit:
            return None
        exp, resp = hit
        if time.time() > exp:
            self._cache.pop(ck, None)
            return None
        return resp

    def store_cached_faq(self, language: str, user_text: str, resp: LLMResponse) -> None:
        if len(user_text.strip()) > 120 or not resp.text:
            return
        if len(self._cache) > 250:
            self._cache.clear()
        ck = self._cache_key(language, user_text)
        self._cache[ck] = (time.time() + CACHE_TTL_SEC, resp)

    async def complete(self, request: LLMRequest) -> LLMResponse:
        candidates = self.key_manager.get_candidate_keys()
        if not candidates:
            raise AllKeysExhaustedError("No healthy LLM keys available.")

        deadline = time.monotonic() + TOTAL_TIMEOUT_BUDGET_SEC
        last_err: Optional[Exception] = None

        for cfg in candidates:
            remaining = deadline - time.monotonic()
            if remaining <= 0.5:
                break
            adapter = self._adapters.get(cfg.provider)
            if not adapter:
                continue

            per_call_req = LLMRequest(
                messages=request.messages,
                max_tokens=request.max_tokens,
                temperature=request.temperature,
                timeout_seconds=min(request.timeout_seconds, remaining),
            )
            try:
                resp = await adapter.complete(cfg, per_call_req)
                resp.text = sanitize_singaari_text(resp.text)
                self.key_manager.mark_success(cfg.slot)
                logger.info(
                    "LLM complete ok slot=%s provider=%s model=%s latency_ms=%s",
                    cfg.slot,
                    cfg.provider,
                    cfg.model,
                    resp.latency_ms,
                )
                return resp
            except LLMProviderError as err:
                if err.is_user_error:
                    logger.info("LLM user error slot=%s status=%s", cfg.slot, err.status_code)
                    raise
                self.key_manager.mark_failure(cfg.slot, err)
                last_err = err
                continue

        raise AllKeysExhaustedError(str(last_err) if last_err else "All LLM keys exhausted.")

    async def stream(self, request: LLMRequest) -> AsyncIterator[str]:
        candidates = self.key_manager.get_candidate_keys()
        if not candidates:
            raise AllKeysExhaustedError("No healthy LLM keys available.")

        deadline = time.monotonic() + TOTAL_TIMEOUT_BUDGET_SEC
        last_err: Optional[Exception] = None

        for cfg in candidates:
            remaining = deadline - time.monotonic()
            if remaining <= 0.5:
                break
            adapter = self._adapters.get(cfg.provider)
            if not adapter:
                continue

            per_call_req = LLMRequest(
                messages=request.messages,
                max_tokens=request.max_tokens,
                temperature=request.temperature,
                timeout_seconds=min(request.timeout_seconds, remaining),
            )
            t0 = time.perf_counter()
            yielded_any = False
            try:
                async for chunk in adapter.stream(cfg, per_call_req):
                    yielded_any = True
                    yield chunk
                self.key_manager.mark_success(cfg.slot)
                logger.info(
                    "LLM stream ok slot=%s provider=%s model=%s latency_ms=%s",
                    cfg.slot,
                    cfg.provider,
                    cfg.model,
                    int((time.perf_counter() - t0) * 1000),
                )
                return
            except LLMProviderError as err:
                if err.is_user_error:
                    raise
                self.key_manager.mark_failure(cfg.slot, err)
                last_err = err
                if yielded_any:
                    # Mid-stream failure: stop retrying so we don't duplicate text
                    return
                continue

        raise AllKeysExhaustedError(str(last_err) if last_err else "All LLM keys exhausted.")

    def status_report(self) -> dict:
        return {
            "strategy": self.key_manager.strategy,
            "total_keys": len(self.key_manager.keys),
            "keys": self.key_manager.get_status_snapshot(),
        }


class OpenAICompatAdapterLazy(BaseLLMAdapter):
    def __init__(self):
        from app.services.llm_gateway.openai_compat_adapter import OpenAICompatAdapter
        self._inner = OpenAICompatAdapter()

    async def complete(self, key_cfg, request):
        return await self._inner.complete(key_cfg, request)

    async def stream(self, key_cfg, request):
        async for chunk in self._inner.stream(key_cfg, request):
            yield chunk


_gateway_singleton: Optional[LLMGateway] = None


def get_llm_gateway() -> LLMGateway:
    global _gateway_singleton
    if _gateway_singleton is None:
        _gateway_singleton = LLMGateway()
    return _gateway_singleton
