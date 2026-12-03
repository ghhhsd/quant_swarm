"""Token 预算守卫（v5.2：超预算显式压缩，不静默截断）。

关键纪律：
截断 messages 会丢 System Prompt 与 few-shot，是最隐蔽的失败模式。
超预算必须显式调用压缩 Skill，并写 context_compacted 事件。
"""
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Awaitable

from quant_swarm.core.llm.errors import BudgetExceeded


@dataclass
class BudgetResult:
    """预算结果。"""
    messages: List[Dict]
    compacted: bool
    original_hash: str
    compacted_hash: str


class BudgetGuard:
    """Token 预算守卫。"""

    def __init__(self,
                 compact_fn: Optional[Callable[[List[Dict]], Awaitable[List[Dict]]]] = None,
                 safety_factor: float = 1.2):
        self.compact_fn = compact_fn
        self.safety_factor = safety_factor

    def estimate_tokens(self, messages: List[Dict]) -> int:
        """估算 Token 数（保守启发式）。"""
        total_chars = sum(len(str(m.get("content", ""))) for m in messages)
        return int(total_chars / 4 * self.safety_factor)

    async def ensure_budget(self, messages: List[Dict],
                            max_tokens: int) -> BudgetResult:
        """确保预算（超预算触发压缩）。"""
        import hashlib, json
        original_hash = hashlib.sha256(
            json.dumps(messages, sort_keys=True).encode()).hexdigest()
        est = self.estimate_tokens(messages)
        if est + max_tokens <= 128000:  # 模型窗口上限
            return BudgetResult(messages, False, original_hash, original_hash)
        if self.compact_fn is None:
            # TODO(v5.3): 接入真实压缩 Skill
            #   - 为什么现在不做: 需要 L2 的 summarize Skill。
            #   - 预期补的阶段: P1
            #   - 关联组件: SkillRegistry
            raise BudgetExceeded(
                f"Token 估算 {est} + {max_tokens} 超窗口，且未接入压缩 Skill")
        compacted = await self.compact_fn(messages)
        compacted_hash = hashlib.sha256(
            json.dumps(compacted, sort_keys=True).encode()).hexdigest()
        return BudgetResult(compacted, True, original_hash, compacted_hash)