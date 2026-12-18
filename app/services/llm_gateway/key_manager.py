import logging
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from app.services.llm_gateway.base import LLMKeyConfig, LLMProviderError

logger = logging.getLogger("singaari.llm_gateway")

DEFAULT_BASE_URLS = {
    "gemini": "https://generativelanguage.googleapis.com/v1beta",
    "anthropic": "https://api.anthropic.com/v1",
    "openai_compat": "https://api.openai.com/v1",
    "groq": "https://api.groq.com/openai/v1",
    "cerebras": "https://api.cerebras.ai/v1",
    "mistral": "https://api.mistral.ai/v1",
}


@dataclass
class KeyHealthState:
    status: str = "healthy"  # "healthy" | "cooling_down" | "disabled"
    cooldown_until: float = 0.0
    success_count: int = 0
    failure_count: int = 0
    last_error_code: Optional[int] = None
    last_error_reason: Optional[str] = None
    last_success_at: Optional[str] = None
    last_failure_at: Optional[str] = None

    def is_available(self, now_ts: Optional[float] = None) -> bool:
        now = time.time() if now_ts is None else now_ts
        if self.status == "disabled":
            return False
        if self.status == "cooling_down":
            if now >= self.cooldown_until:
                self.status = "healthy"
                self.cooldown_until = 0.0
                return True
            return False
        return True


@dataclass
class KeyManager:
    keys: List[LLMKeyConfig] = field(default_factory=list)
    strategy: str = "priority"  # "priority" | "round_robin"
    _health: Dict[int, KeyHealthState] = field(default_factory=dict)
    _rr_cursor: int = 0

    def __post_init__(self) -> None:
        for k in self.keys:
            if k.slot not in self._health:
                self._health[k.slot] = KeyHealthState()

    @classmethod
    def from_env(cls) -> "KeyManager":
        strategy = (os.getenv("LLM_STRATEGY") or "priority").strip().lower()
        if strategy not in ("priority", "round_robin"):
            strategy = "priority"

        configs: List[LLMKeyConfig] = []
        # Discover LLM_KEY_1..N dynamically (check up to 20 slots)
        for slot in range(1, 21):
            raw_key = (os.getenv(f"LLM_KEY_{slot}") or "").strip()
            if not raw_key:
                continue
            provider_raw = (os.getenv(f"LLM_PROVIDER_{slot}") or "openai_compat").strip().lower()
            base_url = (os.getenv(f"LLM_BASE_URL_{slot}") or DEFAULT_BASE_URLS.get(provider_raw, "")).strip()
            model = (os.getenv(f"LLM_MODEL_{slot}") or "").strip()
            label = (os.getenv(f"LLM_LABEL_{slot}") or provider_raw).strip()

            # Map shorthand names to adapter types
            if provider_raw in ("groq", "cerebras", "mistral", "openrouter", "together"):
                adapter_type = "openai_compat"
            else:
                adapter_type = provider_raw

            if not model:
                if adapter_type == "gemini":
                    model = "gemini-2.0-flash"
                elif adapter_type == "anthropic":
                    model = "claude-3-5-haiku-latest"
                else:
                    model = "gpt-4o-mini"

            configs.append(
                LLMKeyConfig(
                    slot=slot,
                    provider=adapter_type,
                    api_key=raw_key,
                    model=model,
                    base_url=base_url,
                    label=label,
                )
            )
        return cls(keys=configs, strategy=strategy)

    def get_candidate_keys(self) -> List[LLMKeyConfig]:
        now = time.time()
        available = [k for k in self.keys if self._health[k.slot].is_available(now)]
        if not available:
            return []
        if self.strategy == "round_robin" and len(available) > 1:
            offset = self._rr_cursor % len(available)
            self._rr_cursor = (self._rr_cursor + 1) % max(1, len(self.keys))
            return available[offset:] + available[:offset]
        return available

    def mark_success(self, slot: int) -> None:
        st = self._health.setdefault(slot, KeyHealthState())
        st.status = "healthy"
        st.cooldown_until = 0.0
        st.success_count += 1
        st.last_success_at = datetime.now(timezone.utc).isoformat()

    def mark_failure(self, slot: int, err: LLMProviderError) -> None:
        st = self._health.setdefault(slot, KeyHealthState())
        st.failure_count += 1
        st.last_error_code = err.status_code
        st.last_error_reason = str(err)[:160]
        st.last_failure_at = datetime.now(timezone.utc).isoformat()

        key_cfg = next((k for k in self.keys if k.slot == slot), None)
        masked = key_cfg.masked_key if key_cfg else "****"
        label = key_cfg.label if key_cfg else f"slot-{slot}"

        if err.is_auth_error:
            st.status = "disabled"
            st.cooldown_until = 0.0
            logger.warning(
                "LLM key slot=%s label=%s key=%s disabled until restart due to auth error (%s)",
                slot,
                label,
                masked,
                err.status_code,
            )
            return

        if err.is_daily_quota:
            tomorrow_utc = (datetime.now(timezone.utc) + timedelta(days=1)).replace(
                hour=0, minute=5, second=0, microsecond=0
            )
            st.status = "cooling_down"
            st.cooldown_until = tomorrow_utc.timestamp()
            logger.warning(
                "LLM key slot=%s label=%s key=%s hit daily quota; cooling down until %s",
                slot,
                label,
                masked,
                tomorrow_utc.isoformat(),
            )
            return

        cooldown = err.retry_after_seconds if err.retry_after_seconds else 60.0
        if err.status_code and err.status_code >= 500:
            cooldown = err.retry_after_seconds if err.retry_after_seconds else 30.0
        elif err.is_timeout:
            cooldown = 20.0
        st.status = "cooling_down"
        st.cooldown_until = time.time() + cooldown
        logger.warning(
            "LLM key slot=%s label=%s key=%s cooling down for %.0fs (%s)",
            slot,
            label,
            masked,
            cooldown,
            err.status_code or "error",
        )

    def get_status_snapshot(self) -> List[dict]:
        now = time.time()
        out = []
        for k in self.keys:
            st = self._health.setdefault(k.slot, KeyHealthState())
            st.is_available(now)  # refresh expired cooldowns
            cd_iso = (
                datetime.fromtimestamp(st.cooldown_until, tz=timezone.utc).isoformat()
                if st.status == "cooling_down" and st.cooldown_until > now
                else None
            )
            out.append(
                {
                    "slot": k.slot,
                    "label": k.label,
                    "provider": k.provider,
                    "model": k.model,
                    "masked_key": k.masked_key,
                    "status": st.status,
                    "cooldown_until": cd_iso,
                    "success_count": st.success_count,
                    "failure_count": st.failure_count,
                    "last_error_code": st.last_error_code,
                    "last_error_reason": st.last_error_reason,
                    "last_success_at": st.last_success_at,
                    "last_failure_at": st.last_failure_at,
                }
            )
        return out
