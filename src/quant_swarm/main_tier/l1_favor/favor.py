"""
FavorLayer 兼容层。

保留旧的原子接口 `validate(narrative, code)`，内部委托给两个门。
新代码应该直接用 `NarrativeGate` + `FactorGate`，不要用这个兼容层。

旧接口的问题：
- `validate(narrative, code)` 需要 code，但 code 是 L2 的产出，
  而 L2 又需要"叙事已预承诺"才能运行。
- 这个接口把"叙事预承诺"和"因子校验"混在一个原子调用里，
  导致 L1/L2 循环依赖。

新接口：
- `NarrativeGate.commit(narrative)` → NarrativeGateResult
- L2 编码
- `FactorGate.validate(narrative, commitment, code)` → FavorResult
"""
from typing import Optional

from quant_swarm.main_tier.l1_favor.narrative import Narrative
from quant_swarm.main_tier.l1_favor.narrative_gate import NarrativeGate, NarrativeGateResult
from quant_swarm.main_tier.l1_favor.factor_gate import FactorGate, FavorResult
from quant_swarm.main_tier.l0_governance import GovernanceLayer
from quant_swarm.core.llm import AuditedLLMClient
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG


class FavorLayer:
    """
    FaVOR 门面（兼容层）。

    内部委托给 NarrativeGate + FactorGate。
    新代码应该直接用两个门，不要用这个类。
    """

    def __init__(self,
                 semantic_probe_llm: AuditedLLMClient,
                 governance: GovernanceLayer,
                 codegen_llm: Optional[AuditedLLMClient] = None,
                 event_log: Optional[EventLog] = None):
        log = event_log or GLOBAL_EVENT_LOG
        self.narrative_gate = NarrativeGate(log)
        self.factor_gate = FactorGate(
            semantic_probe_llm, governance,
            codegen_llm=codegen_llm, event_log=log,
        )

    def validate(self, narrative: Narrative, code: str) -> FavorResult:
        """
        兼容旧接口：一次性完成叙事 commit + 因子校验。

        注意：这仍然假设"先有 code"。
        如果你的流程是"叙事 → L2 → code → 校验"，
        请直接用两个门，不要用这个接口。
        """
        ng_result = self.narrative_gate.commit(narrative)
        if not ng_result.passed:
            return FavorResult(
                passed=False,
                hid=narrative.hid,
                narrative=narrative,
                failure_type=ng_result.failure_type,
                failure_trace=ng_result.failure_trace,
            )
        return self.factor_gate.validate(
            narrative, ng_result.commitment, code,
        )