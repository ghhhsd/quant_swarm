"""
L1 门面：组合叙事预承诺 + 事实校验 + LLM 校验 + 失败分流。
"""
from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any

from main_tier.l1_favor.narrative import (
    Narrative, NarrativeCommitment, NarrativeCommitter,
)
from main_tier.l1_favor.facts import FactChecker, FactCheckResult
from main_tier.l1_favor.validator import (
    HeterogeneousValidator, ValidatorVerdict,
)
from main_tier.l1_favor.failure import (
    FailureType, FailureTrace,
)
from main_tier.l0_governance import GovernanceLayer
from main_tier.l2_agents.llm_client import LLMClient
from core.event_log import EventLog, GLOBAL_EVENT_LOG


@dataclass
class FavorResult:
    """L1 校验结果。"""
    passed: bool
    hid: str
    narrative: Optional[Narrative] = None
    narrative_commitment: Optional[NarrativeCommitment] = None
    code: Optional[str] = None
    failure_type: Optional[FailureType] = None
    failure_trace: Optional[FailureTrace] = None
    fact_results: List[FactCheckResult] = field(default_factory=list)
    validator_verdict: Optional[ValidatorVerdict] = None

    @property
    def narrative_hash(self) -> Optional[str]:
        return (self.narrative_commitment.hash
                if self.narrative_commitment else None)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "passed": self.passed,
            "hid": self.hid,
            "narrative": self.narrative.to_dict() if self.narrative else None,
            "narrative_hash": self.narrative_hash,
            "code": self.code,
            "failure_type": (self.failure_type.value
                             if self.failure_type else None),
            "failure_trace": (self.failure_trace.to_dict()
                              if self.failure_trace else None),
            "fact_results": [
                {"ok": r.ok, "constraint": r.constraint, "reason": r.reason}
                for r in self.fact_results
            ],
            "validator_verdict": (
                {
                    "llm_pass": self.validator_verdict.llm_pass,
                    "mechanism_valid": self.validator_verdict.mechanism_valid,
                    "data_observable": self.validator_verdict.data_observable,
                    "counterexamples": self.validator_verdict.counterexamples,
                    "reason": self.validator_verdict.reason,
                } if self.validator_verdict else None
            ),
        }


class FavorLayer:
    """FaVOR 门面。"""

    def __init__(self,
                 validator_llm: LLMClient,
                 governance: GovernanceLayer,
                 codegen_llm: Optional[LLMClient] = None,
                 event_log: Optional[EventLog] = None):
        log = event_log or GLOBAL_EVENT_LOG
        self.committer = NarrativeCommitter(log)
        self.fact_checker = FactChecker()
        self.validator = HeterogeneousValidator(
            validator_llm, governance, codegen_llm=codegen_llm,
        )
        self.gov = governance
        self.event_log = log

    def validate(self, narrative: Narrative, code: str) -> FavorResult:
        hid = narrative.hid

        try:
            commitment = self.committer.commit(narrative)
        except ValueError as e:
            return self._fail(hid, FailureType.LOGIC, "narrative",
                              f"叙事提交失败: {e}")

        fact_results = self.fact_checker.check_all(narrative, code)
        for r in fact_results:
            if not r.ok:
                ftype = (FailureType.DATA if r.constraint == "data_observability"
                         else FailureType.LOGIC)
                return self._fail(hid, ftype, "fact_check", r.reason,
                                  commitment=commitment,
                                  fact_results=fact_results)

        try:
            verdict = self.validator.run(narrative, code)
        except Exception as e:
            return self._fail(hid, FailureType.LOGIC, "llm_validate",
                              f"LLM 校验失败: {e}",
                              commitment=commitment,
                              fact_results=fact_results)

        if not verdict.llm_pass:
            ftype = (FailureType.DATA if not verdict.data_observable
                     else FailureType.LOGIC)
            return self._fail(
                hid, ftype, "llm_validate",
                f"LLM 校验失败: {verdict.reason}; "
                f"反例: {verdict.counterexamples}",
                commitment=commitment, fact_results=fact_results,
                verdict=verdict,
            )

        self.event_log.append("favor_passed", {
            "hid": hid,
            "narrative_hash": commitment.hash,
        })
        return FavorResult(
            passed=True,
            hid=hid,
            narrative=narrative,
            narrative_commitment=commitment,
            code=code,
            fact_results=fact_results,
            validator_verdict=verdict,
        )

    def _fail(self, hid: str, failure_type: FailureType, stage: str,
              message: str,
              commitment: Optional[NarrativeCommitment] = None,
              fact_results: Optional[List[FactCheckResult]] = None,
              verdict: Optional[ValidatorVerdict] = None) -> FavorResult:
        trace = FailureTrace(
            hid=hid, failure_type=failure_type, stage=stage,
            message=message,
            context={"narrative_hash": commitment.hash if commitment else None},
        )
        self.event_log.append("favor_failed", trace.to_dict())
        return FavorResult(
            passed=False, hid=hid,
            narrative=commitment.narrative if commitment else None,
            narrative_commitment=commitment,
            failure_type=failure_type,
            failure_trace=trace,
            fact_results=fact_results or [],
            validator_verdict=verdict,
        )