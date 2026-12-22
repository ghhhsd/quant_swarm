"""
叙事门（不依赖 code）。

职责：
1. 叙事层校验：机制族非空、可证伪陈述非空、经济学逻辑非空
2. 叙事哈希锁定（回测前）
3. 写入不可变日志

不依赖 code，因此可以在 L2 之前独立运行。
"""
from dataclasses import dataclass
from typing import Optional

from qagents.l1_favor.narrative import (
    Narrative, NarrativeCommitment, NarrativeCommitter,
)
from qkernel.failure import FailureType, FailureTrace
from qledger.event_log import SqliteEventLog

from qledger.events import NARRATIVE_GATE_FAILED, NARRATIVE_GATE_PASSED

@dataclass
class NarrativeGateResult:
    """叙事门结果。"""
    passed: bool
    hid: str
    narrative: Narrative
    commitment: Optional[NarrativeCommitment] = None
    failure_type: Optional[FailureType] = None
    failure_trace: Optional[FailureTrace] = None

    def to_dict(self):
        return {
            "passed": self.passed,
            "hid": self.hid,
            "narrative_hash": (self.commitment.hash
                               if self.commitment else None),
            "failure_type": (self.failure_type.value
                             if self.failure_type else None),
            "failure_trace": (self.failure_trace.to_dict()
                              if self.failure_trace else None),
        }


class NarrativeGate:
    """叙事门。"""

    def __init__(self, event_log: SqliteEventLog):
        self.event_log = event_log
        self.committer = NarrativeCommitter(self.event_log)

    def commit(self, narrative: Narrative) -> NarrativeGateResult:
        """
        叙事预承诺 + 叙事层校验。

        失败归为 LOGIC（叙事层问题，不是因子问题）。
        """
        # 1) 叙事层校验（不依赖 code）
        if not narrative.mechanism_family or \
                not narrative.mechanism_family.strip():
            return self._fail(narrative, "mechanism_family 不能为空")
        if not narrative.falsifiable_statement or \
                not narrative.falsifiable_statement.strip():
            return self._fail(narrative, "可证伪陈述不能为空")
        if not narrative.economic_logic or \
                not narrative.economic_logic.strip():
            return self._fail(narrative, "经济学逻辑不能为空")
        if not narrative.conditions:
            return self._fail(narrative, "生效条件不能为空")

        # Q139 断口 2：叙事声明的可观测字段必须全部 ∈ DSL 合法清单，
        # 与 AST 校验器 / dsl_contract_text() 共用同一真相源。
        from qagents.l1_favor.facts import FactChecker
        obs = FactChecker().check_narrative_observability(narrative)
        if not obs.ok:
            return self._fail(narrative, obs.reason)

        # 2) 哈希 commit（回测前锁定）
        try:
            commitment = self.committer.commit(narrative)
        except ValueError as e:
            # 重复 commit 是调用方纪律错误：必须显式抛出，不能降级为一次
            # 普通门禁失败（否则上层会误以为可以重试同一叙事）。
            if "禁止二次 commit" in str(e):
                raise
            return self._fail(narrative, f"叙事提交失败: {e}")

        self.event_log.append(NARRATIVE_GATE_PASSED, {
            "hid": narrative.hid,
            "narrative_hash": commitment.hash,
        })

        return NarrativeGateResult(
            passed=True,
            hid=narrative.hid,
            narrative=narrative,
            commitment=commitment,
        )

    def _fail(self, narrative: Narrative,
              message: str) -> NarrativeGateResult:
        trace = FailureTrace(
            hid=narrative.hid,
            failure_type=FailureType.LOGIC,
            stage="narrative_gate",
            message=message,
        )
        self.event_log.append(NARRATIVE_GATE_FAILED, trace.to_dict())
        return NarrativeGateResult(
            passed=False,
            hid=narrative.hid,
            narrative=narrative,
            failure_type=FailureType.LOGIC,
            failure_trace=trace,
        )