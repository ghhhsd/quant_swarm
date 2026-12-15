"""LLM 客户端（v5.2：一个内核 + 一个适配器 + 三份配置）。

设计出处：
- OpenAI 兼容端点：OpenAI API 规范 + DeepSeek/Qwen 兼容模式文档
- Capabilities 声明：MCP capabilities 模式
- Circuit Breaker / Bulkhead：Michael Nygard《Release It!》
- 指数退避 + 抖动：AWS Architecture Blog

v5.5 修正：本文件原先导入了已不存在的符号（core.llm.throttler /
ContextCompacted / ExactMatchCache），导致 `import core.llm` 直接失败，
连带所有 Agent 无法加载。现按磁盘上的真实模块名对齐：
- throttler.py  →  rate_limiter.py（RateLimiter, Priority）
- ContextCompacted  →  BudgetResult
- ExactMatchCache  →  LLMCache
- ProviderCircuitBreaker  →  CircuitBreaker
"""
from qllm.errors import (
    LLMError, SchemaViolation, ProviderError, BudgetExceeded, CircuitOpen,
)
from qllm.config import (
    Capabilities, ProviderConfig, PROVIDERS, get_provider_config, get_api_key,
)
from qllm.adapter import OpenAICompatibleAdapter
from qllm.fingerprint import RequestFingerprint
from qllm.snapshot_store import SnapshotStore
from qllm.defensive_parser import DefensiveParser, ParseError
from qllm.rate_limiter import RateLimiter, Priority
from qllm.circuit_breaker import CircuitBreaker, CircuitBreakerOpen
from qllm.budget_guard import BudgetGuard, BudgetResult
from qllm.cost_tracker import CostTracker, CostBudgetExceeded, PRICING
from qllm.retry_policy import RetryPolicy, RetryDecision
from qllm.cache import LLMCache
from qllm.provider_health import (
    ProviderPaused, ProviderHealthError, ProbeResult, ProviderHealthGate,
    probe_provider_async, probe_provider, probe_all_async,
)
from qllm.routing import (
    ROLE_PROFILE, PROFILE_PROVIDER, PROFILE_PROVIDER_ENV,
    PROFILE_MODEL_ENV,
    HETEROGENEITY_LIMIT,
    RoutingDecision, NonLLMRoleError, RoutingViolationError,
    HeterogeneityLimitError, routing_table_hash, effective_profile_mapping,
    effective_profile_model,
    validate_routing_table, resolve_provider, assert_route_honored,
)
from qllm.model_lineage import (
    ModelConfigRegistry, ScorePoint, config_key, segment_scores,
    assert_same_segment, assert_series_same_segment,
    mark_degraded, is_degraded, assert_countable_in_n, assert_promotable,
    assert_no_implicit_fallback, audit_provider_switch, reject_fallback,
    quarantine, CrossSegmentComparisonError, DegradedProductError,
    ImplicitFallbackError,
)
from qllm.audited_client import (
    AuditedLLMClient, LLMResponse, create_llm_client,
)
from qops.runmode import (
    RunMode, RuntimeMode, ModeViolationError,
    assert_mode_consistent, enter_mode,
)

# ProviderCircuitBreaker 是 CircuitBreaker 的历史别名，保留以兼容旧引用。
ProviderCircuitBreaker = CircuitBreaker

__all__ = [
    # errors
    "LLMError", "SchemaViolation", "ProviderError",
    "BudgetExceeded", "CircuitOpen",
    # config
    "Capabilities", "ProviderConfig", "PROVIDERS", "get_provider_config",
    "get_api_key",
    # adapter
    "OpenAICompatibleAdapter",
    # fingerprint
    "RequestFingerprint",
    # snapshot
    "SnapshotStore",
    # parser
    "DefensiveParser", "ParseError",
    # rate limiter
    "RateLimiter", "Priority",
    # circuit breaker
    "CircuitBreaker", "CircuitBreakerOpen", "ProviderCircuitBreaker",
    # budget
    "BudgetGuard", "BudgetResult",
    # cost tracking
    "CostTracker", "CostBudgetExceeded", "PRICING",
    # retry
    "RetryPolicy", "RetryDecision",
    # cache
    "LLMCache",
    # provider health (v6.8)
    "ProviderPaused", "ProviderHealthError", "ProbeResult",
    "ProviderHealthGate", "probe_provider_async", "probe_provider",
    "probe_all_async",
    # client / factory
    "AuditedLLMClient", "LLMResponse", "create_llm_client",
    # v2 阶段3 显式双态门控
    "RunMode", "RuntimeMode", "ModeViolationError",
    "assert_mode_consistent", "enter_mode",
    # v6.0 provider lineage
    "ROLE_PROFILE", "PROFILE_PROVIDER", "PROFILE_PROVIDER_ENV",
    "PROFILE_MODEL_ENV",
    "HETEROGENEITY_LIMIT",
    "RoutingDecision", "NonLLMRoleError", "RoutingViolationError",
    "HeterogeneityLimitError", "routing_table_hash",
    "effective_profile_mapping", "effective_profile_model",
    "validate_routing_table",
    "resolve_provider", "assert_route_honored",
    "ModelConfigRegistry", "ScorePoint", "config_key", "segment_scores",
    "assert_same_segment", "assert_series_same_segment",
    "mark_degraded", "is_degraded", "assert_countable_in_n",
    "assert_promotable", "assert_no_implicit_fallback",
    "audit_provider_switch", "reject_fallback", "quarantine",
    "CrossSegmentComparisonError", "DegradedProductError",
    "ImplicitFallbackError",
]
