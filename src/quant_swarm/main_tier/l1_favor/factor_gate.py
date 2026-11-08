"""
因子门（依赖 code）。

职责：
1. 非 LLM 事实校验（数据可观测性 / 经济先验 / 机制对齐）
2. 异构 LLM 校验（三阶段拆解）
3. 组合判定（两者都通过才 passed）

在 L2 之后运行，因为需要 code。

`FavorResult` 也从 favor.py 移到这里——它是因子门的产出，不是叙事门的。
"""
from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any

from main_tier.l1_favor.narrative import Narrative, NarrativeCommitment
from main_tier.l1_favor.facts import FactChecker, FactCheckResult
from main_tier.l1_favor.validator import (
    HeterogeneousValidator, ValidatorVerdict,
)
from main_tier.l1_favor.failure import FailureType, FailureTrace
from main_tier.l0_governance import GovernanceLayer
from main_tier.l2_agents.llm_client import LLMClient
from core.event_log import EventLog, GLOBAL_EVENT_LOG


@dataclass
class FavorResult:
    """
    因子门结果。

    字段与旧 FavorResult 兼容，但构造方式不同：
    - 旧：FavorLayer.validate(narrative, code) 原子构造
    - 新：FactorGate.validate(narrative, commitment, code) 分阶段构造
    """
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
            "narrative": (self.narrative.to_dict()
                          if self.narrative else None),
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
                    "mechanism_valid": (
                        self.validator_verdict.mechanism_valid),
                    "data_observable": (
                        self.validator_verdict.data_observable),
                    "counterexamples": (
                        self.validator_verdict.counterexamples),
                    "reason": self.validator_verdict.reason,
                } if self.validator_verdict else None
            ),
        }


class FactorGate:
    """因子门。"""

    def __init__(self,
                 validator_llm: LLMClient,
                 governance: GovernanceLayer,
                 codegen_llm: Optional[LLMClient] = None,
                 event_log: Optional[EventLog] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self.fact_checker = FactChecker()
        self.validator = HeterogeneousValidator(
            validator_llm, governance, codegen_llm=codegen_llm,
        )

    def validate(self,
                 narrative: Narrative,
                 commitment: NarrativeCommitment,
                 code: str) -> FavorResult:
        """
        因子校验。

        前置条件：
        - narrative 和 commitment 由 NarrativeGate 产出
        - commitment.narrative.hid == narrative.hid
        - code 由 L2 编码产出
        """
        hid = narrative.hid

        # 0) 前置条件校验
        if commitment is None:
            return self._fail(
                hid, FailureType.LOGIC, "precondition",
                "commitment 为空（必须先用 NarrativeGate.commit）",
                narrative=narrative,
            )
        if commitment.narrative.hid != hid:
            return self._fail(
                hid, FailureType.LOGIC, "precondition",
                f"commitment.hid ({commitment.narrative.hid}) "
                f"!= narrative.hid ({hid})",
                narrative=narrative, commitment=commitment,
            )

        # 1) 非 LLM 事实校验
        fact_results = self.fact_checker.check_all(narrative, code)
        for r in fact_results:
            if not r.ok:
                ftype = (FailureType.DATA
                         if r.constraint == "data_observability"
                         else FailureType.LOGIC)
                return self._fail(
                    hid, ftype, "fact_check", r.reason,
                    narrative, commitment, code, fact_results,
                )

        # 2) 异构 LLM 校验
        try:
            verdict = self.validator.run(narrative, code)
        except Exception as e:
            return self._fail(
                hid, FailureType.LOGIC, "llm_validate",
                f"LLM 校验失败: {e}",
                narrative, commitment, code, fact_results,
            )

        if not verdict.llm_pass:
            ftype = (FailureType.DATA if not verdict.data_observable
                     else FailureType.LOGIC)
            return self._fail(
                hid, ftype, "llm_validate",
                f"LLM 校验失败: {verdict.reason}; "
                f"反例: {verdict.counterexamples}",
                narrative, commitment, code, fact_results, verdict,
            )

        # 3) 全部通过
        self.event_log.append("factor_gate_passed", {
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

    def _fail(self, hid: str, failure_type: FailureType,
              stage: str, message: str,
              narrative=None, commitment=None, code=None,
              fact_results=None, verdict=None) -> FavorResult:
        trace = FailureTrace(
            hid=hid, failure_type=failure_type, stage=stage,
            message=message,
            context={"narrative_hash": (commitment.hash
                                        if commitment else None)},
        )
        self.event_log.append("factor_gate_failed", trace.to_dict())
        return FavorResult(
            passed=False, hid=hid,
            narrative=narrative,
            narrative_commitment=commitment,
            code=code,
            failure_type=failure_type,
            failure_trace=trace,
            fact_results=fact_results or [],
            validator_verdict=verdict,
        )