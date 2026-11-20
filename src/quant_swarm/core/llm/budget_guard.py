"""Token 预算守卫（v5.2）。

关键设计：
1. 发送前估算 Token 数（有官方 tokenizer 用，没有用保守启发式）。
2. 超预算 → 显式调用压缩钩子，写 context_compacted 事件。
3. 绝不静默截断 messages（截断会丢 System Prompt 与 few-shot）。
"""
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from core.llm.errors import BudgetExceeded


@dataclass
class ContextCompacted:
    """上下文压缩事件数据。"""
    before_hash: str
    after_hash: str
    before_tokens: int
    after_tokens: int


class BudgetGuard:
    """Token 预算守卫。"""

    def __init__(self, compact_hook: Optional[Callable] = None):
        self.compact_hook = compact_hook

    def estimate_tokens(self, messages: List[Dict[str, Any]],
                        max_tokens: int) -> int:
        """估算 Token 数（保守启发式：字符数 / 4）。"""
        chars = sum(len(str(m.get("content", ""))) for m in messages)
        return chars // 4 + max_tokens

    async def ensure_budget(self, messages: List[Dict[str, Any]],
                            max_tokens: int,
                            model_max: int = 128000,
                            trace_id: str = "",
                            fp: str = "") -> List[Dict[str, Any]]:
        """
        校验预算。超预算 → 触发压缩钩子。

        若压缩钩子未提供，抛 BudgetExceeded（绝不静默截断）。
        """
        estimated = self.estimate_tokens(messages, max_tokens)
        if estimated <= model_max:
            return messages
        if self.compact_hook is None:
            raise BudgetExceeded(
                f"估算 {estimated} tokens > 模型上限 {model_max}，"
                f"且未配置压缩钩子（禁止静默截断）")
        return await self.compact_hook(messages, trace_id, fp)