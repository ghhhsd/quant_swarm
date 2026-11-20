"""LLM 错误类型（v5.2）。

关键设计：
1. 确定性异常，不隐式自愈。
2. 错误分类对应不同的处置策略（重试 / 丢弃 / 上报）。
"""


class LLMError(Exception):
    """LLM 错误基类。"""
    pass


class SchemaViolation(LLMError):
    """解析 / 校验失败（确定性抛出，不在内核内自愈）。"""
    pass


class ProviderError(LLMError):
    """4xx / 5xx 错误。"""
    def __init__(self, provider: str, status_code: int, message: str):
        super().__init__(f"{provider} {status_code}: {message[:500]}")
        self.provider = provider
        self.status_code = status_code


class BudgetExceeded(LLMError):
    """Token 预算超限（应触发压缩，不应静默截断）。"""
    pass


class CircuitOpen(LLMError):
    """熔断打开，快速失败。"""
    pass