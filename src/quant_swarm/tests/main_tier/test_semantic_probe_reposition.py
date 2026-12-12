"""v6.11 异构 LLM 校验器归位：semantic_probe 降为旁路证据，不再一票否决。

覆盖：
1. 角色重分类：semantic_probe → LLM_AGENT（可走 provider）；validator 仍
   INVARIANT_REFEREE（确定性裁判，保留）。
2. LLM 校验结论不驱动 gate：llm_pass=False 时因子门仍可 passed（最终 gate
   由 facts.py 确定性校验 + 因果隔离/方向一致性决定）。
3. 旁路证据落事件流：semantic_probe_verdict / semantic_probe_error 事件。
4. 探针异常不阻断 gate。
"""
import pytest
import numpy as np

from quant_swarm.main_tier.l1_favor import (
    NarrativeGate, FactorGate, Narrative, Direction, DecayPattern,
)
from quant_swarm.main_tier.l2_agents.llm_client import StubLLMClient
from quant_swarm.main_tier.l1_favor.semantic_probe import SemanticProbe
from quant_swarm.main_tier.l0_governance import GovernanceLayer
from quant_swarm.core.role_taxonomy import RoleClass, role_class, is_referee
from quant_swarm.core.config import KernelConfig
from quant_swarm.core.event_log import SqliteEventLog


def _make_gov(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    gov = GovernanceLayer(KernelConfig(), event_log=log)
    gov.start_round(budget_n=20, triggered_by="test")
    return gov, log


def _make_narrative(hid="h_test", family="momentum",
                    direction=Direction.LONG,
                    decay=DecayPattern.PERSISTENT):
    return Narrative(
        hid=hid, mechanism_family=family,
        direction=direction,
        conditions=["高流动性市场"],
        decay=decay,
        economic_logic="动量延续效应",
        falsifiable_statement="若 OOS 期 IC 不显著为正，则假设被证伪",
    )


# ----------------------------------------------------------------------
# 角色重分类
# ----------------------------------------------------------------------
def test_semantic_probe_is_llm_agent_and_has_provider():
    assert role_class("semantic_probe") == RoleClass.LLM_AGENT
    assert not is_referee("semantic_probe")


def test_validator_remains_invariant_referee():
    # 裁判 validator 保留不动（指 referee_panel 的确定性裁判）
    assert role_class("validator") == RoleClass.INVARIANT_REFEREE
    assert is_referee("validator")


def test_heterogeneous_validator_role_is_semantic_probe():
    assert SemanticProbe.role == "semantic_probe"


# ----------------------------------------------------------------------
# 一票否决权移除：llm_pass=False 不再阻断 gate
# ----------------------------------------------------------------------
class _FailProbeLLM(StubLLMClient):
    """模拟语义探针输出 verdict=fail（但仍应不阻断 gate）。"""

    def complete(self, prompt, *, role, temperature=0.7,
                 max_tokens=1024, seed=None):
        import json
        from quant_swarm.main_tier.l2_agents.llm_client import LLMCallRecord
        return LLMCallRecord(
            agent_role=role, model=self.model, temperature=temperature,
            prompt=prompt,
            output=json.dumps({
                "mechanism_valid": False,
                "data_observable": False,
                "counterexamples": ["伪逻辑反例"],
                "verdict": "fail",
                "reason": "机制不成立",
            }, ensure_ascii=False),
            tokens_in=1, tokens_out=1,
        )


def test_llm_fail_does_not_block_gate(tmp_path):
    """核心归位断言：语义探针判 fail，因子门仍可 passed。"""
    gov, log = _make_gov(tmp_path)
    ng = NarrativeGate(log)
    n = _make_narrative()
    commitment = ng.commit(n).commitment

    fg = FactorGate(
        _FailProbeLLM("semantic_probe"), gov,
        codegen_llm=StubLLMClient("codegen", seed=1),
        event_log=log,
    )
    # 表达式通过 facts.py 确定性校验（momentum 用 returns）
    result = fg.validate(n, commitment, "ts_mean(returns, 20)")
    assert result.passed is True
    # 旁路证据仍在结果里（供分析），但不 gate
    assert result.semantic_probe_verdict is not None
    assert result.semantic_probe_verdict.llm_pass is False


def test_semantic_probe_verdict_event_recorded(tmp_path):
    """旁路证据落事件流。"""
    gov, log = _make_gov(tmp_path)
    ng = NarrativeGate(log)
    n = _make_narrative()
    commitment = ng.commit(n).commitment

    fg = FactorGate(
        _FailProbeLLM("semantic_probe"), gov,
        codegen_llm=StubLLMClient("codegen", seed=1),
        event_log=log,
    )
    fg.validate(n, commitment, "ts_mean(returns, 20)")

    events = [e.event_type for e in log.events]
    assert "semantic_probe_verdict" in events
    probe = [e for e in log.events
             if e.event_type == "semantic_probe_verdict"][0]
    assert probe.payload["llm_pass"] is False
    assert probe.payload["counterexamples"] == ["伪逻辑反例"]


def test_probe_exception_does_not_block_gate(tmp_path):
    """探针抛异常不阻断 gate，只留 semantic_probe_error 事件。"""
    gov, log = _make_gov(tmp_path)
    ng = NarrativeGate(log)
    n = _make_narrative()
    commitment = ng.commit(n).commitment

    class _CrashProbe(StubLLMClient):
        def complete(self, prompt, *, role, temperature=0.7,
                     max_tokens=1024, seed=None):
            raise RuntimeError("probe crashed")

    fg = FactorGate(
        _CrashProbe("semantic_probe"), gov,
        codegen_llm=StubLLMClient("codegen", seed=1),
        event_log=log,
    )
    result = fg.validate(n, commitment, "ts_mean(returns, 20)")
    assert result.passed is True
    events = [e.event_type for e in log.events]
    assert "semantic_probe_error" in events


def test_facts_still_gate(tmp_path):
    """确定性事实校验仍是最终 gate：机制族不匹配仍会失败。"""
    gov, log = _make_gov(tmp_path)
    ng = NarrativeGate(log)
    n = _make_narrative(family="liquidity")
    commitment = ng.commit(n).commitment

    fg = FactorGate(
        StubLLMClient("semantic_probe"), gov, event_log=log,
    )
    # liquidity 要求 turnover/volume，但用 returns → 确定性校验失败
    result = fg.validate(n, commitment, "ts_mean(returns, 20)")
    assert result.passed is False
    assert result.failure_trace.stage == "fact_check"
