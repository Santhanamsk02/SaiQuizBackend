from dataclasses import dataclass, field
from typing import AsyncIterator, Dict, List, Optional


@dataclass
class LLMMessage:
    role: str  # "system" | "user" | "assistant"
    content: str


@dataclass
class LLMKeyConfig:
    slot: int
    provider: str  # "openai_compat" | "gemini" | "anthropic"
    api_key: str
    model: str
    base_url: str = ""
    label: str = ""

    @property
    def masked_key(self) -> str:
        k = (self.api_key or "").strip()
        if len(k) <= 4:
            return "****"
        return f"***{k[-4:]}"


@dataclass
class LLMRequest:
    messages: List[LLMMessage]
    max_tokens: int = 320
    temperature: float = 0.6
    timeout_seconds: float = 12.0


@dataclass
class LLMResponse:
    text: str
    provider: str
    model: str
    key_slot: int
    latency_ms: int
    raw_meta: Dict = field(default_factory=dict)


class LLMProviderError(Exception):
    def __init__(
        self,
        message: str,
        status_code: Optional[int] = None,
        retry_after_seconds: Optional[float] = None,
        is_daily_quota: bool = False,
        is_auth_error: bool = False,
        is_user_error: bool = False,
        is_timeout: bool = False,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds
        self.is_daily_quota = is_daily_quota
        self.is_auth_error = is_auth_error
        self.is_user_error = is_user_error
        self.is_timeout = is_timeout


class BaseLLMAdapter:
    """Provider-agnostic adapter interface. Add a new file implementing these two methods."""

    async def complete(self, key_cfg: LLMKeyConfig, request: LLMRequest) -> LLMResponse:
        raise NotImplementedError

    async def stream(self, key_cfg: LLMKeyConfig, request: LLMRequest) -> AsyncIterator[str]:
        resp = await self.complete(key_cfg, request)
        if resp.text:
            yield resp.text
