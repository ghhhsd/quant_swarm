"""单轮演化入口。

v5.3 P2-1：轮末扫描 pending Learnings，对 applied_at + after_window 期
           的 proposal 调用 PromptGate.finalize()。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import List

from main_tier.l7_agent_evolution.prompt_gate import PromptGate
from main_tier.l7_agent_evolution.frozen_params import VERIFICATION_PARAMS
from main_tier.l7_agent_evolution.skill_state_tracker import _query_with_filter


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso(s: str) -> datetime:
    return datetime.fromisoformat(s)


def scan_and_finalize_pending(gate: PromptGate, event_log,
                              as_of: str = None) -> List[str]:
    """扫描 pending Learnings，对到期 proposal 调 finalize。

    到期条件：applied_at + after_window 期 <= as_of（默认 now）。
    返回已 finalize 的 proposal_id 列表。
    """
    as_of_dt = _parse_iso(as_of) if as_of else datetime.now(timezone.utc)
    pending = _query_with_filter(
        event_log, "prompt_learning_applied", {"verified": False})
    finalized: List[str] = []
    for ev in pending:
        p = ev.payload
        applied_at = _parse_iso(p["applied_at"])
        # 用"期"近似"天"
        due = applied_at + timedelta(days=VERIFICATION_PARAMS.after_window)
        if due <= as_of_dt:
            gate.finalize(p["proposal_id"])
            finalized.append(p["proposal_id"])
    return finalized


def run_single_round(round_idx: int, orchestrator, gate: PromptGate,
                     event_log) -> dict:
    """单轮演化主流程（骨架，调用原有 Orchestrator）。"""
    result = orchestrator.run(round_idx)
    finalized = scan_and_finalize_pending(gate, event_log)
    result["l7_finalized"] = finalized
    return result

# TODO(v5.4): "期"与"天"的换算需用交易日历，而非 timedelta(days=N)。
#   为什么：after_window 语义是"期"（交易日），当前近似为天，长假期会失准。
#   预期阶段：v5.4
#   关联组件：core/data/calendar.py（若存在）