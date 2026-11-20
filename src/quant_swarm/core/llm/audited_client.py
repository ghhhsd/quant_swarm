"""统一内核（v5.2：单一内核 + 薄适配器 + 三份配置）。

关键设计：
1. 内核只做一件事：把请求变成确定性、可审计、带血统的 HTTP 调用。
2. 无隐式行为：不隐式重试、不隐式截断、不隐式换模型。
3. 事件流是唯一事实源；快照 append-only。
4. 缓存命中写事件，不重复计入 N。
"""
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import httpx

from core.event_log import EventLog, GLOBAL_EVENT_LOG
from core.llm.adapter import OpenAICompatibleAdapter
from core.llm.budget_guard import BudgetGuard
from core.llm.cache import LLMCache
from core.llm.circuit_breaker import ProviderCircuitBreaker
from core.llm.config import PROVIDERS, ProviderConfig
from core.llm.defensive_parser import DefensiveParser
from core.llm.fingerprint import RequestFingerprint
from core.llm.rate_limiter import RateLimiter, Priority
from core.llm.snapshot_store import SnapshotStore


@dataclass
class LLMResponse:
    """LLM 响应。"""
    ok: bool
    output: str = ""
    data: Any = None
    fingerprint: str = ""
    trace_id: str = ""
    snapshot_ref: str = ""
    cache_hit: bool = False
    usage: Optional[Dict] = None
    error: Optional[str] = None


class AuditedLLMClient:
    """统一内核。"""

    def __init__(self,
                 event_log: Optional[EventLog] = None,
                 snapshot_store: Optional[SnapshotStore] = None,
                 rate_limiter: Optional[RateLimiter] = None,
                 circuit_breaker: Optional[ProviderCircuitBreaker] = None,
                 budget_guard: Optional[BudgetGuard] = None,
                 cache: Optional[LLMCache] = None,
                 providers: Optional[Dict[str, ProviderConfig]] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self.snapshot_store = snapshot_store or SnapshotStore()
        self.rate_limiter = rate_limiter or RateLimiter()
        self.circuit_breaker = circuit_breaker or ProviderCircuitBreaker()
        self.budget_guard = budget_guard or BudgetGuard()
        self.cache = cache or LLMCache()
        self.providers = providers or PROVIDERS
        self._adapters: Dict[str, OpenAICompatibleAdapter] = {
            name: OpenAICompatibleAdapter(cfg)
            for name, cfg in self.providers.items()
        }
        self._http = httpx.AsyncClient(limits=httpx.Limits(max_connections=64))

    async def complete(self, *,
                       messages: List[Dict[str, Any]],
                       provider: str,
                       trace_id: str,
                       schema: Optional[dict] = None,
                       temperature: float = 0.0,
                       max_tokens: int = 4096,
                       tools: Optional[list] = None,
                       priority: int = Priority.ANALYST) -> LLMResponse:
        """发起调用（无隐式重试）。"""
        if provider not in self.providers:
            return LLMResponse(ok=False, error=f"未知 provider: {provider}")
        cfg = self.providers[provider]

        # 1) 指纹
        params = {"temperature": temperature, "max_tokens": max_tokens}
        fp = RequestFingerprint.compute(
            provider, cfg.pinned_model, messages, params, schema)

        # 2) 缓存检查（仅 temperature=0 且无 tools）
        if self.cache.can_use(temperature, tools):
            cached = self.cache.get(fp.combined_hash)
            if cached is not None:
                self.event_log.append("llm_call_completed", {
                    "fingerprint": fp.combined_hash,
                    "trace_id": trace_id,
                    "cache_hit": True,
                })
                return LLMResponse(
                    ok=True, output=cached.get("text", ""),
                    data=cached.get("data"), fingerprint=fp.combined_hash,
                    trace_id=trace_id, cache_hit=True,
                    usage=cached.get("usage"),
                )

        # 3) 熔断 + 限流
        self.circuit_breaker.ensure_closed(provider)
        await self.rate_limiter.acquire(
            provider, cfg.rpm, cfg.max_concurrency, priority)
        try:
            # 4) 预算守卫
            budget = await self.budget_guard.ensure_budget(messages, max_tokens)
            if budget.compacted:
                self.event_log.append("context_compacted", {
                    "fingerprint": fp.combined_hash,
                    "original_hash": budget.original_hash,
                    "compacted_hash": budget.compacted_hash,
                })

            # 5) 快照请求
            payload = {
                "messages": budget.messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "json_mode": schema is not None,
                "tools": tools,
            }
            req_ref = self.snapshot_store.save(
                fp.combined_hash, {"payload": payload}, {})

            # 6) 发请求
            self.event_log.append("llm_call_initiated", {
                "fingerprint": fp.combined_hash,
                "trace_id": trace_id,
                "provider": provider,
            })
            try:
                raw = await self._adapters[provider].chat(payload, self._http)
            except Exception as e:
                self.event_log.append("llm_call_failed", {
                    "fingerprint": fp.combined_hash,
                    "trace_id": trace_id,
                    "error": type(e).__name__,
                    "req_ref": req_ref,
                })
                self.circuit_breaker.record_failure(provider, e)
                return LLMResponse(
                    ok=False, fingerprint=fp.combined_hash,
                    trace_id=trace_id, snapshot_ref=req_ref,
                    error=f"{type(e).__name__}: {e}",
                )

            # 7) 快照响应 + 用量归一化
            resp_ref = self.snapshot_store.save(
                fp.combined_hash, {"payload": payload}, raw)
            usage = self._normalize_usage(raw)
            self.event_log.append("llm_call_completed", {
                "fingerprint": fp.combined_hash,
                "trace_id": trace_id,
                "req_ref": req_ref,
                "resp_ref": resp_ref,
                "usage": usage,
                "cache_hit": False,
            })
            self.circuit_breaker.record_success(provider)

            # 8) 防御性解析 + 本地校验
            text = raw["choices"][0]["message"].get("content") or ""
            data = None
            if schema is not None:
                data = DefensiveParser.parse_json_block(text)
                DefensiveParser.validate_schema(data, schema)

            # 9) 写缓存（仅 temperature=0 且无 tools）
            if self.cache.can_use(temperature, tools):
                self.cache.put(fp.combined_hash,
                               {"text": text, "data": data, "usage": usage})

            return LLMResponse(
                ok=True, output=text, data=data,
                fingerprint=fp.combined_hash, trace_id=trace_id,
                snapshot_ref=resp_ref, usage=usage,
            )
        finally:
            self.rate_limiter.release(provider)

    @staticmethod
    def _normalize_usage(raw: dict) -> Dict[str, int]:
        """归一化 usage 字段（三家字段名可能不同）。"""
        usage = raw.get("usage", {}) or {}
        return {
            "input_tokens": int(usage.get("prompt_tokens", 0)),
            "output_tokens": int(usage.get("completion_tokens", 0)),
            "total_tokens": int(usage.get("total_tokens", 0)),
        }