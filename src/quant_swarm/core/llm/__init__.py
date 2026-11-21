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
from core.llm.errors import (
    LLMError, SchemaViolation, ProviderError, BudgetExceeded, CircuitOpen,
)
from core.llm.config import (
    Capabilities, ProviderConfig, PROVIDERS, get_provider_config, get_api_key,
)
from core.llm.adapter import OpenAICompatibleAdapter
from core.llm.fingerprint import RequestFingerprint
from core.llm.snapshot_store import SnapshotStore
from core.llm.defensive_parser import DefensiveParser, ParseError
from core.llm.rate_limiter import RateLimiter, Priority
from core.llm.circuit_breaker import CircuitBreaker, CircuitBreakerOpen
from core.llm.budget_guard import BudgetGuard, BudgetResult
from core.llm.retry_policy import RetryPolicy, RetryDecision
from core.llm.cache import LLMCache
from core.llm.audited_client import (
    AuditedLLMClient, LLMResponse, create_llm_client,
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
    # retry
    "RetryPolicy", "RetryDecision",
    # cache
    "LLMCache",
    # client / factory
    "AuditedLLMClient", "LLMResponse", "create_llm_client",
]
