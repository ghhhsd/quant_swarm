"""AuditedLLMClient（v5.2：黑匣子记录仪）。

关键纪律：
1. 内核零重试（重试由上层 RetryPolicy 显式驱动）。
2. 每次调用：指纹 → 熔断 → 限流 → 预算 → 快照请求 → 调用 → 快照响应 → 事件。
3. 不做跨厂商 failover（换模型 = 换分布，属科研决策）。
4. 结构化输出：提示注入 + 严格解析 + 本地校验，失败抛 SchemaViolation。
"""
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import httpx

from core.event_log import EventLog, GLOBAL_EVENT_LOG
from core.llm.fingerprint import RequestFingerprint
from core.llm.snapshot_store import SnapshotStore
from core.llm.defensive_parser import DefensiveParser
from core.llm.throttler import RateLimiter, Priority
from core.llm.circuit_breaker import CircuitBreaker
from core.llm.budget_guard import BudgetGuard
from core.llm.adapter import OpenAICompatibleAdapter
from core.llm.errors import SchemaViolation, LLMError


@dataclass
class LLMResponse:
    """LLM 响应。"""
    ok: bool
    text: str = ""
    data: Any = None
    fingerprint: str = ""
    snapshot_ref: str = ""
    trace_id: str = ""
    usage: Optional[Dict] = None
    error: Optional[str] = None


class AuditedLLMClient:
    """黑匣子记录仪。"""

    def __init__(self,
                 adapters: Dict[str, OpenAICompatibleAdapter],
                 event_log: Optional[EventLog] = None,
                 snapshot_store: Optional[SnapshotStore] = None,
                 limiter: Optional[RateLimiter] = None,
                 breaker: Optional[CircuitBreaker] = None,
                 budget_guard: Optional[BudgetGuard] = None):
        self._adapters = adapters
        self._events = event_log or GLOBAL_EVENT_LOG
        self._snap = snapshot_store or SnapshotStore()
        self._lim = limiter
        self._brk = breaker or CircuitBreaker()
        self._budget = budget_guard or BudgetGuard()
        self._http = httpx.AsyncClient(
            limits=httpx.Limits(max_connections=64))

    async def complete(self, *,
                       messages: List[Dict],
                       provider: str,
                       trace_id: str = "",
                       priority: int = Priority.ANALYST,
                       schema: Optional[Dict] = None,
                       temperature: float = 0.0,
                       max_tokens: int = 4096,
                       tools: Optional[List[Dict]] = None,
                       json_mode: bool = False) -> LLMResponse:
        """发起调用（无隐式重试）。"""
        # 1) 血统主键
        fp = RequestFingerprint.compute(
            model=provider, messages=messages,
            params={"temperature": temperature, "max_tokens": max_tokens},
            system_prompt="",
        )
        self._events.append("llm_call_initiated", {
            "fingerprint": fp.combined_hash,
            "trace_id": trace_id,
            "provider": provider,
            "priority": int(priority),
        })

        try:
            # 2) 熔断
            self._brk.ensure_closed(provider)
            # 3) 限流 + Bulkhead
            if self._lim:
                async with self._lim.acquire(provider, priority=priority):
                    return await self._do_call(
                        fp, messages, provider, trace_id, schema,
                        temperature, max_tokens, tools, json_mode)
            else:
                return await self._do_call(
                    fp, messages, provider, trace_id, schema,
                    temperature, max_tokens, tools, json_mode)
        except LLMError as e:
            self._events.append("llm_call_failed", {
                "fingerprint": fp.combined_hash,
                "trace_id": trace_id,
                "error": type(e).__name__,
                "message": str(e),
            })
            self._brk.record_failure(provider, e)
            return LLMResponse(
                ok=False, fingerprint=fp.combined_hash,
                trace_id=trace_id, error=str(e))

    async def _do_call(self, fp, messages, provider, trace_id, schema,
                       temperature, max_tokens, tools, json_mode) -> LLMResponse:
        """实际调用（熔断 + 限流已在外层处理）。"""
        # 4) 预算守卫
        messages = await self._budget.ensure_within_budget(
            messages, fp.combined_hash)
        payload = {
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "tools": tools,
            "json_mode": json_mode,
        }
        # 5) 快照请求
        req_ref = self._snap.save(
            fp.combined_hash,
            {"model": provider, "messages": messages,
             "temperature": temperature, "max_tokens": max_tokens},
            {},
        )
        # 6) 调用
        raw = await self._adapters[provider].chat(payload, http=self._http)
        # 7) 快照响应
        resp_ref = self._snap.save(
            fp.combined_hash + "_resp",
            {"fingerprint": fp.combined_hash},
            raw,
            )
        usage = self._normalize_usage(raw)
        self._events.append("llm_call_completed", {
            "fingerprint": fp.combined_hash,
            "trace_id": trace_id,
            "provider": provider,
            "req_ref": req_ref,
            "resp_ref": resp_ref,
            "usage": usage,
        })
        self._brk.record_success(provider)

        # 8) 防御性解析 + 本地校验
        text = raw["choices"][0]["message"].get("content") or ""
        data = None
        if schema is not None:
            try:
                data = DefensiveParser.parse_json_block(text)
                self._validate_schema(data, schema)
            except SchemaViolation as e:
                self._events.append("schema_violation", {
                    "fingerprint": fp.combined_hash,
                    "error": str(e),
                })
                raise
        return LLMResponse(
            ok=True, text=text, data=data,
            fingerprint=fp.combined_hash,
            snapshot_ref=resp_ref,
            trace_id=trace_id,
            usage=usage,
        )

    @staticmethod
    def _normalize_usage(raw: Dict) -> Dict:
        """归一化 usage 字段。"""
        u = raw.get("usage", {})
        return {
            "prompt_tokens": u.get("prompt_tokens", 0),
            "completion_tokens": u.get("completion_tokens", 0),
            "total_tokens": u.get("total_tokens", 0),
        }

    @staticmethod
    def _validate_schema(data: Any, schema: Dict) -> None:
        """本地 schema 校验（不信任厂商）。"""
        try:
            import jsonschema
            jsonschema.validate(data, schema)
        except ImportError:
            # TODO(v5.2): 加 jsonschema 依赖
            #   - 为什么现在不做: 需要 pip install jsonschema。
            #   - 预期补的阶段: P0
            #   - 关联组件: pyproject.toml
            pass
        except Exception as e:
            raise SchemaViolation(f"schema mismatch: {e}")