"""LLM 客户端（v5.2：一个内核 + 一个适配器 + 三份配置）。

设计出处：
- OpenAI 兼容端点：OpenAI API 规范 + DeepSeek/Qwen 兼容模式文档
- Capabilities 声明：MCP capabilities 模式
- Circuit Breaker / Bulkhead：Michael Nygard《Release It!》
- 指数退避 + 抖动：AWS Architecture Blog
"""
from core.llm.errors import (
    LLMError, SchemaViolation, ProviderError, BudgetExceeded, CircuitOpen,
)
from core.llm.config import (
    Capabilities, ProviderConfig, PROVIDERS, get_provider_config,
)
from core.llm.adapter import OpenAICompatibleAdapter
from core.llm.fingerprint import RequestFingerprint
from core.llm.snapshot_store import SnapshotStore
from core.llm.defensive_parser import DefensiveParser, ParseError
from core.llm.throttler import RateLimiter, Priority
from core.llm.circuit_breaker import CircuitBreaker, CircuitBreakerOpen
from core.llm.budget_guard import BudgetGuard, ContextCompacted
from core.llm.retry_policy import RetryPolicy, RetryDecision
from core.llm.cache import ExactMatchCache
from core.llm.audited_client import AuditedLLMClient, LLMResponse

__all__ = [
    # errors
    "LLMError", "SchemaViolation", "ProviderError",
    "BudgetExceeded", "CircuitOpen",
    # config
    "Capabilities", "ProviderConfig", "PROVIDERS", "get_provider_config",
    # adapter
    "OpenAICompatibleAdapter",
    # fingerprint
    "RequestFingerprint",
    # snapshot
    "SnapshotStore",
    # parser
    "DefensiveParser", "ParseError",
    # throttler
    "RateLimiter", "Priority",
    # circuit breaker
    "CircuitBreaker", "CircuitBreakerOpen",
    # budget
    "BudgetGuard", "ContextCompacted",
    # retry
    "RetryPolicy", "RetryDecision",
    # cache
    "ExactMatchCache",
    # client
    "AuditedLLMClient", "LLMResponse",
]