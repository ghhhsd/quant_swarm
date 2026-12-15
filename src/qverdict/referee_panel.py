"""裁判三票编排（v5.9 G4）：串行短路 + 短路点可审计。

角色固定为 validator → risk_guard → position_reviewer（与 role_taxonomy
的 INVARIANT_REFEREE 一致），全部不可进化。

编排语义定为**串行短路**：一票拒绝即停后续票，但被短路的票仍写一条
`executed=False` 的投票事件，理由记为"短路未执行：X 已拒绝"。这样既省
算力，又保留"另外两票本会怎样"的信息边界（不伪造它们的实际判定）。

权威记录是事件流；trace 只引用事件（见 v5.9 G5）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

REFEREE_ORDER: Tuple[str, ...] = (
    "validator", "risk_guard", "position_reviewer",
)

REFEREE_VOTE_CAST = "referee_vote_cast"
REFEREE_SHORT_CIRCUIT = "referee_short_circuit"
FACTOR_REFEREE_REJECTED = "factor_referee_rejected"


@dataclass
class RefereeVote:
    role: str
    admitted: bool
    reason: str
    executed: bool = True
    input_fingerprint: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "role": self.role, "admitted": self.admitted,
            "reason": self.reason, "executed": self.executed,
            "input_fingerprint": self.input_fingerprint,
        }


def conservative_vote(role: str, item: Dict[str, Any],
                      ctx: Dict[str, Any]) -> Tuple[bool, str]:
    """默认票：保守放行，只在明确违规时拒绝（避免误杀正常候选）。"""
    expression = str(item.get("expression") or "").strip()
    if not expression:
        return False, "空表达式"
    if role == "validator":
        forbidden = ("__import__", "eval(", "exec(", "open(", "subprocess")
        hits = [token for token in forbidden if token in expression]
        if hits:
            return False, f"表达式含禁用执行入口: {hits}"
    elif role == "risk_guard":
        metrics = item.get("metrics")
        sharpe = getattr(metrics, "sharpe", None)
        if sharpe is not None and float(sharpe) < 0:
            return False, "样本内 Sharpe 为负"
    elif role == "position_reviewer":
        turnover = item.get("turnover")
        if turnover is not None and float(turnover) > 1.0:
            return False, "换手超过 100% 上限"
    return True, "未发现明确违规"


class InvariantRefereePanel:
    """三票串行短路面板。"""

    def __init__(self, event_log=None,
                 voters: Optional[Dict[str, Callable]] = None,
                 short_circuit: bool = True):
        self.event_log = event_log
        self.voters = dict(voters or {})
        self.short_circuit = short_circuit

    def evaluate(self, item: Dict[str, Any],
                 ctx: Dict[str, Any]) -> List[RefereeVote]:
        votes: List[RefereeVote] = []
        stopped_at = ""
        hid = str(item.get("hid", ""))

        for role in REFEREE_ORDER:
            if self.short_circuit and any(not v.admitted for v in votes):
                vote = RefereeVote(
                    role=role, admitted=True,
                    reason=f"短路未执行：{stopped_at} 已拒绝",
                    executed=False,
                )
            else:
                fn = self.voters.get(role, conservative_vote)
                admitted, reason = fn(role, item, ctx)
                vote = RefereeVote(
                    role=role, admitted=bool(admitted), reason=str(reason),
                    input_fingerprint=f"{hid}:{role}",
                )
                if not vote.admitted and not stopped_at:
                    stopped_at = role

            votes.append(vote)
            self._append(REFEREE_VOTE_CAST, {
                "hid": hid, "batch_id": ctx.get("batch_id", ""),
                "round_idx": ctx.get("round_idx", 0),
                **vote.to_dict(),
            })

        if stopped_at:
            skipped = [v.role for v in votes if not v.executed]
            self._append(REFEREE_SHORT_CIRCUIT, {
                "hid": hid, "stopped_at": stopped_at,
                "skipped_roles": skipped,
                "note": "未执行的票不伪造判定结果",
            })
        return votes

    def _append(self, event_type: str, payload: Dict[str, Any]) -> None:
        if self.event_log is not None:
            self.event_log.append(event_type, payload)
