"""单轮演化入口。

v5.3 P2-1：轮末扫描 pending Learnings，对到期 proposal 调用 PromptGate.finalize()。

v6.14 语义修正：原 `scan_and_finalize_pending` 用 `timedelta(days=after_window)`
把 `after_window`（其真实语义是「验证窗口内的评分条数 N」，见
`prompt_gate.finalize` 里 `before_window`/`after_window` 的 `[-N:]` 切片用法）
误当成「天数」，导致长假期/非交易日失准。到期判断本就不该基于时间流逝，而应
基于「applied_at 之后已积累的评分条数」，该逻辑已由 `PromptGate.finalize`
内部完成。故此处对齐 `PromptGate.finalize_due()`：直接对每个 pending 调
`finalize()`，不再引入 timedelta / 交易日历。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import List

from quant_swarm.main_tier.l7_agent_evolution.prompt_gate import PromptGate
from quant_swarm.main_tier.l7_agent_evolution.skill_state_tracker import _pending_applied


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso(s: str) -> datetime:
    return datetime.fromisoformat(s)


def scan_and_finalize_pending(gate: PromptGate, event_log,
                              as_of: str = None) -> List[str]:
    """扫描 pending Learnings，对每个 pending 调 finalize（语义对齐 finalize_due）。

    到期判断由 `PromptGate.finalize` 内部完成（基于 before_window/after_window
    的评分条数语义），不基于时间流逝。as_of 参数保留以兼容旧调用签名，但不参与
    判定（finalize 依赖事件流里的评分条数，而非 wall-clock）。

    返回已 finalize 的 proposal_id 列表。
    """
    pending = _pending_applied(event_log)
    finalized: List[str] = []
    for ev in pending:
        p = ev.payload
        proposal_id = p.get("proposal_id")
        if not proposal_id:
            continue
        try:
            gate.finalize(proposal_id)
            finalized.append(proposal_id)
        except ValueError:
            # 事件流里存在旧 applied 但无对应 proposal，跳过不阻断（同 finalize_due）。
            continue
    return finalized


def run_single_round(round_idx: int, orchestrator, gate: PromptGate | None,
                     event_log, **kwargs) -> dict:
    """单轮演化主流程（链 B 生产入口，调用 Orchestrator 12 步 Saga）。

    gate：显式 PromptGate；传 None 时回退到 orchestrator 惰性构造的
    `prompt_gate`（生产装配无须手搓 5 个 gate 依赖）。kwargs 透传给
    `orchestrator.run`（total_budget / manual_review_passed 等阶段契约字段）。
    """
    result = orchestrator.run(round_idx, **kwargs)
    effective_gate = gate or getattr(orchestrator, "prompt_gate", None)
    finalized = (scan_and_finalize_pending(effective_gate, event_log)
                 if effective_gate is not None else [])
    result["l7_finalized"] = finalized
    return result
