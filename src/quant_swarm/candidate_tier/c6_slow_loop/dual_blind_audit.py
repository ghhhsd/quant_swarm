"""
双向盲样抽检。
"""
from dataclasses import dataclass, field
from typing import Dict, List, Optional
import numpy as np
import json
from pathlib import Path
import time


@dataclass
class AuditRecord:
    """单次审计记录。"""
    anonymous_id: str
    audited: bool
    decision: str
    reason: str
    forward_sharpe: float
    forward_ci_low: float
    timestamp: float

    def to_dict(self):
        return {
            "anonymous_id": self.anonymous_id,
            "audited": self.audited,
            "decision": self.decision,
            "reason": self.reason,
            "forward_sharpe": self.forward_sharpe,
            "forward_ci_low": self.forward_ci_low,
            "timestamp": self.timestamp,
        }


@dataclass
class AuditRoundResult:
    """一轮审计结果。"""
    round_idx: int
    n_total: int
    n_audited: int
    n_accepted: int
    n_rejected: int
    decisions: List[AuditRecord] = field(default_factory=list)

    def to_aggregate(self) -> Dict:
        return {
            "round_idx": self.round_idx,
            "n_total": self.n_total,
            "n_audited": self.n_audited,
            "n_accepted": self.n_accepted,
            "n_rejected": self.n_rejected,
        }


class IsolatedAuditLog:
    """独立审计日志。"""

    def __init__(self, path: str = "audit_events.jsonl"):
        self.path = Path(path)
        self._records: List[AuditRecord] = []
        if self.path.exists():
            self._load()

    def _load(self):
        with open(self.path, "r", encoding="utf-8") as f:
            for line in f:
                d = json.loads(line)
                self._records.append(AuditRecord(**d))

    def append(self, record: AuditRecord) -> None:
        self._records.append(record)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record.to_dict(), ensure_ascii=False) + "\n")

    def get_all(self) -> List[AuditRecord]:
        return list(self._records)

    def get_aggregate(self) -> Dict:
        n_audited = sum(1 for r in self._records if r.audited)
        n_accepted = sum(1 for r in self._records
                         if r.audited and r.decision == "accept")
        n_rejected = sum(1 for r in self._records
                         if r.audited and r.decision == "reject")
        return {
            "n_total_records": len(self._records),
            "n_audited": n_audited,
            "n_accepted": n_accepted,
            "n_rejected": n_rejected,
        }


class DualBlindAuditor:
    """双向盲样抽检器。"""

    def __init__(self, audit_ratio: float = 0.10,
                 min_audit: int = 5,
                 ci_threshold: float = 0.3,
                 auditor_seed: int = 999,
                 audit_log_path: str = "audit_events.jsonl"):
        self.audit_ratio = audit_ratio
        self.min_audit = min_audit
        self.ci_threshold = ci_threshold
        self.auditor_seed = auditor_seed
        self.audit_log = IsolatedAuditLog(audit_log_path)
        self._round_idx = 0
        self._anon_map: Dict[str, str] = {}

    def _anonymize(self, fids: List[str]) -> Dict[str, str]:
        rng = np.random.default_rng(self.auditor_seed)
        perm = rng.permutation(len(fids))
        return {fids[i]: f"audit_{perm[i]:04d}" for i in range(len(fids))}

    def audit_round(self,
                    forward_results: Dict[str, Dict]) -> AuditRoundResult:
        self._round_idx += 1
        fids = list(forward_results.keys())
        n = len(fids)
        if n == 0:
            return AuditRoundResult(
                round_idx=self._round_idx,
                n_total=0, n_audited=0, n_accepted=0, n_rejected=0,
            )

        n_audit = max(int(self.audit_ratio * n), min(self.min_audit, n))
        n_audit = min(n_audit, n)

        rng = np.random.default_rng(self.auditor_seed + self._round_idx)
        indices = set(rng.choice(n, size=n_audit, replace=False).tolist())

        anon_map = self._anonymize(fids)
        self._anon_map.update(anon_map)

        records: List[AuditRecord] = []
        n_accepted = 0
        n_rejected = 0

        for i, fid in enumerate(fids):
            anon_id = anon_map[fid]
            fr = forward_results[fid]
            if i not in indices:
                rec = AuditRecord(
                    anonymous_id=anon_id, audited=False,
                    decision="skip", reason="未抽中",
                    forward_sharpe=fr.get("forward_sharpe", 0.0),
                    forward_ci_low=fr.get("forward_ci_low", 0.0),
                    timestamp=time.time(),
                )
                records.append(rec)
                self.audit_log.append(rec)
                continue

            ci_low = fr.get("forward_ci_low", 0.0)
            if ci_low > self.ci_threshold:
                rec = AuditRecord(
                    anonymous_id=anon_id, audited=True,
                    decision="accept",
                    reason=f"CI 下界 {ci_low:.3f} > {self.ci_threshold}",
                    forward_sharpe=fr.get("forward_sharpe", 0.0),
                    forward_ci_low=ci_low,
                    timestamp=time.time(),
                )
                n_accepted += 1
            else:
                rec = AuditRecord(
                    anonymous_id=anon_id, audited=True,
                    decision="reject",
                    reason=f"CI 下界 {ci_low:.3f} <= {self.ci_threshold}",
                    forward_sharpe=fr.get("forward_sharpe", 0.0),
                    forward_ci_low=ci_low,
                    timestamp=time.time(),
                )
                n_rejected += 1
            records.append(rec)
            self.audit_log.append(rec)

        return AuditRoundResult(
            round_idx=self._round_idx,
            n_total=n, n_audited=n_audit,
            n_accepted=n_accepted, n_rejected=n_rejected,
            decisions=records,
        )

    def get_aggregate(self) -> Dict:
        return self.audit_log.get_aggregate()

    def get_anon_map(self) -> Dict[str, str]:
        return dict(self._anon_map)