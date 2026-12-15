"""v5.6 批次 D：强类型阶段契约（补回原 P2-10）。

Orchestrator 阶段间此前用弱类型 `ctx: Dict[str, Any]`，节点靠约定键名传值，
拼写错误只能运行时静默 KeyError。本模块提供 ResearchContext：
- 启动时对外部注入的关键字做白名单 + 类型校验，错别字确定性抛错；
- 与跨 Agent 结构化消息共用同一套契约定义（避免两套 schema 漂移）；
- 不替换内部 dict 流转（兼容既有节点），只在入口把好关。

验收：注入错别字键名 → 确定性抛 UnknownContextFieldError，而非静默通过。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Set


class UnknownContextFieldError(ValueError):
    """阶段契约外的未知字段（通常是拼写错误）。"""


class ContextTypeError(TypeError):
    """字段类型不符合契约。"""


# 允许外部通过 run(**kwargs) 注入的键（阶段内部产出键不在此列）。
EXTERNAL_CONTEXT_KEYS: Set[str] = {
    "session_id", "user_id", "tenant", "round_idx", "batch_id", "purpose",
    "total_budget", "panel", "regime", "manual_review_passed",
    "research_policy", "network_factory", "evolution_tick_fn",
    "l7_write_cycle_fn", "nightly_grader", "quarterly_reflector",
    "prompt_gate", "performance_facts", "thresholds", "drift_sentinel",
    "learnings_provider", "debate_summary", "gate", "degradation_policy",
    "user_narratives", "data_version_hash",
    # Q59 接线：实验锚点在组合根构造（数据指纹/代码版本/provider/阈值/seed），
    # 经契约白名单进入阶段 ctx，最终由 NightlyGrader 写 scores（无锚点不落分）。
    "experiment_anchor", "run_context", "run_lifecycle",
    # 裁判judge 可注入（默认子进程隔离实现）；只产判定，不参与评分。
    "referee_judge_fn",
}

# 少数键有明确类型约束。
_EXPECTED_TYPES: Dict[str, tuple] = {
    "round_idx": (int,),
    "total_budget": (int,),
    "manual_review_passed": (bool,),
    "session_id": (str,),
    "batch_id": (str,),
}


@dataclass
class ResearchContext:
    """阶段契约的强类型视图（入口校验，内部仍以 dict 流转）。"""
    round_idx: int = 1
    batch_id: str = "batch_001"
    session_id: str = ""
    data: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_kwargs(cls, kwargs: Dict[str, Any],
                    extra_allowed: Set[str] | None = None) -> "ResearchContext":
        allowed = EXTERNAL_CONTEXT_KEYS | (extra_allowed or set())
        unknown = set(kwargs) - allowed
        if unknown:
            raise UnknownContextFieldError(
                f"未知阶段契约字段: {sorted(unknown)}；"
                f"允许字段: {sorted(allowed)}"
            )
        for key, expected in _EXPECTED_TYPES.items():
            if key in kwargs and not isinstance(kwargs[key], expected):
                raise ContextTypeError(
                    f"字段 {key} 期望 {expected}，实际 {type(kwargs[key])}"
                )
        return cls(
            round_idx=int(kwargs.get("round_idx", 1)),
            batch_id=str(kwargs.get("batch_id", "batch_001")),
            session_id=str(kwargs.get("session_id", "")),
            data=dict(kwargs),
        )

    def to_dict(self) -> Dict[str, Any]:
        d = dict(self.data)
        d.setdefault("round_idx", self.round_idx)
        d.setdefault("batch_id", self.batch_id)
        return d


__all__ = [
    "ResearchContext", "EXTERNAL_CONTEXT_KEYS", "UnknownContextFieldError",
    "ContextTypeError",
]
