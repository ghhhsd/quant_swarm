"""
结构化盲样抽检协议。
"""
from dataclasses import dataclass, field
from typing import List, Dict, Optional
import numpy as np
from scipy import stats as scipy_stats


@dataclass
class SlowLoopResult:
    fid: str
    forward_sharpe: float
    forward_ci_low: float
    forward_ci_high: float
    n_obs: int


@dataclass
class AuditDecision:
    anonymous_id: str
    audited: bool
    decision: str
    reason: str


@dataclass
class AuditRoundResult:
    round_idx: int
    n_total: int
    n_audited: int
    n_accepted: int
    n_rejected: int
    decisions: List[AuditDecision] = field(default_factory=list)


class BlindAuditor:
    """结构化盲样抽检器。"""

    def __init__(self,
                 audit_ratio: float = 0.10,
                 min_audit: int = 5,
                 ci_threshold: float = 0.3,
                 auditor_seed: int = 999,
                 confidence: float = 0.95):
        self.audit_ratio = audit_ratio
        self.min_audit = min_audit
        self.ci_threshold = ci_threshold
        self.auditor_seed = auditor_seed
        self.confidence = confidence
        self._round_idx = 0

    def _anonymize(self, fids: List[str]) -> Dict[str, str]:
        rng = np.random.default_rng(self.auditor_seed)
        perm = rng.permutation(len(fids))
        return {fids[i]: f"audit_{perm[i]:04d}" for i in range(len(fids))}

    def audit_round(self, results: List[SlowLoopResult]) -> AuditRoundResult:
        self._round_idx += 1
        n = len(results)
        n_audit = max(int(self.audit_ratio * n), min(self.min_audit, n))
        n_audit = min(n_audit, n)

        rng = np.random.default_rng(self.auditor_seed + self._round_idx)
        indices = set(rng.choice(n, size=n_audit, replace=False).tolist())

        fids = [r.fid for r in results]
        anon_map = self._anonymize(fids)

        decisions = []
        n_accepted = 0
        n_rejected = 0
        for i, r in enumerate(results):
            anon_id = anon_map[r.fid]
            if i not in indices:
                decisions.append(AuditDecision(
                    anonymous_id=anon_id, audited=False,
                    decision="skip", reason="未抽中",
                ))
                continue
            if r.forward_ci_low > self.ci_threshold:
                decisions.append(AuditDecision(
                    anonymous_id=anon_id, audited=True,
                    decision="accept",
                    reason=f"CI 下界 {r.forward_ci_low:.3f} > {self.ci_threshold}",
                ))
                n_accepted += 1
            else:
                decisions.append(AuditDecision(
                    anonymous_id=anon_id, audited=True,
                    decision="reject",
                    reason=f"CI 下界 {r.forward_ci_low:.3f} <= {self.ci_threshold}",
                ))
                n_rejected += 1

        return AuditRoundResult(
            round_idx=self._round_idx,
            n_total=n, n_audited=n_audit,
            n_accepted=n_accepted, n_rejected=n_rejected,
            decisions=decisions,
        )