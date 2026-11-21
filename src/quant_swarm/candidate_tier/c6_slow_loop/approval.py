"""
审批协议（ACCEPTED → COMMITTED）。
"""
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List
import json
import time
from pathlib import Path


class ApprovalRole(str, Enum):
    RISK_OFFICER = "risk_officer"
    PORTFOLIO_MANAGER = "portfolio_manager"


class ApprovalDecision(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


def _jsonable(value):
    """把 numpy 标量/容器归一为可 JSON 序列化的 Python 原生值。"""
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if hasattr(value, "item"):
        try:
            return _jsonable(value.item())
        except (ValueError, AttributeError):
            pass
    return value


@dataclass
class ApprovalRecord:
    fid: str
    role: ApprovalRole
    decision: ApprovalDecision
    reason: str
    evidence: Dict
    reviewer: str
    timestamp: float
    sequence: int

    def to_dict(self):
        return {
            "fid": self.fid,
            "role": self.role.value,
            "decision": self.decision.value,
            "reason": self.reason,
            "evidence": _jsonable(self.evidence),
            "reviewer": self.reviewer,
            "timestamp": self.timestamp,
            "sequence": self.sequence,
        }


class IsolatedApprovalLog:
    """独立审批日志。"""

    def __init__(self, path: str = "approval_events.jsonl"):
        self.path = Path(path)
        self._records: List[ApprovalRecord] = []
        if self.path.exists():
            self._load()

    def _load(self):
        with open(self.path, "r", encoding="utf-8") as f:
            for line in f:
                d = json.loads(line)
                d["role"] = ApprovalRole(d["role"])
                d["decision"] = ApprovalDecision(d["decision"])
                self._records.append(ApprovalRecord(**d))

    def append(self, record: ApprovalRecord) -> None:
        self._records.append(record)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record.to_dict(), ensure_ascii=False) + "\n")

    def get_history(self, fid: str) -> List[ApprovalRecord]:
        return [r for r in self._records if r.fid == fid]

    def get_all(self) -> List[ApprovalRecord]:
        return list(self._records)


class ApprovalProtocol:
    """审批协议。"""

    def __init__(self, forward_ci_threshold: float = 0.3,
                 marginal_gain_threshold: float = 0.02,
                 approval_log_path: str = "approval_events.jsonl"):
        self.forward_ci_threshold = forward_ci_threshold
        self.marginal_gain_threshold = marginal_gain_threshold
        self.approval_log = IsolatedApprovalLog(approval_log_path)
        self._pending: Dict[str, List[ApprovalRecord]] = {}

    def submit(self, fid: str, forward_ci_low: float,
               audit_passed: bool, capacity_tier: str,
               marginal_gain: float) -> Dict:
        records = []
        evidence = {
            "forward_ci_low": forward_ci_low,
            "audit_passed": audit_passed,
            "capacity_tier": capacity_tier,
            "marginal_gain": marginal_gain,
        }

        risk_reasons = []
        if forward_ci_low <= self.forward_ci_threshold:
            risk_reasons.append(
                f"前向 CI 下界 {forward_ci_low:.3f} <= {self.forward_ci_threshold}"
            )
        if not audit_passed:
            risk_reasons.append("盲样未通过")

        risk_decision = (ApprovalDecision.REJECTED if risk_reasons
                         else ApprovalDecision.APPROVED)
        risk_record = ApprovalRecord(
            fid=fid, role=ApprovalRole.RISK_OFFICER,
            decision=risk_decision,
            reason="; ".join(risk_reasons) if risk_reasons else "风控通过",
            evidence=evidence,
            reviewer="risk_officer_auto",
            timestamp=time.time(),
            sequence=1,
        )
        self.approval_log.append(risk_record)
        records.append(risk_record)

        if risk_decision == ApprovalDecision.REJECTED:
            return {"status": "rejected", "records": records}

        pm_reasons = []
        if capacity_tier == "tier_reject":
            pm_reasons.append("容量档位 REJECT")
        if marginal_gain <= self.marginal_gain_threshold:
            pm_reasons.append(
                f"组合边际增益 {marginal_gain:.4f} <= "
                f"{self.marginal_gain_threshold}"
            )

        pm_decision = (ApprovalDecision.REJECTED if pm_reasons
                       else ApprovalDecision.APPROVED)
        pm_record = ApprovalRecord(
            fid=fid, role=ApprovalRole.PORTFOLIO_MANAGER,
            decision=pm_decision,
            reason="; ".join(pm_reasons) if pm_reasons else "PM 通过",
            evidence=evidence,
            reviewer="pm_auto",
            timestamp=time.time(),
            sequence=2,
        )
        self.approval_log.append(pm_record)
        records.append(pm_record)

        status = ("approved" if pm_decision == ApprovalDecision.APPROVED
                  else "rejected")
        return {"status": status, "records": records}

    def get_history(self, fid: str) -> List[ApprovalRecord]:
        return self.approval_log.get_history(fid)