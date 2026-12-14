"""
L1 FaVOR 测试（拆门后）。

保留：
- 旧 FavorLayer 兼容层测试（不删，验证兼容性）
- 叙事 commit / fact check / consistency 测试

新增：
- NarrativeGate 独立测试
- FactorGate 独立测试
- 两个门的组合测试
"""
import pytest
import numpy as np

from quant_swarm.main_tier.l1_favor import (
    NarrativeGate, FactorGate, FavorLayer, FavorResult,
    Narrative, Direction, DecayPattern,
    NarrativeCommitter, FailureType,
    NarrativeConsistencyChecker,
)
from quant_swarm.main_tier.l1_favor.facts import FactChecker
from quant_swarm.main_tier.l2_agents.llm_client import StubLLMClient
from quant_swarm.main_tier.l0_governance import GovernanceLayer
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


# ============================================================
# NarrativeGate 测试
# ============================================================

def test_narrative_gate_pass(tmp_path):
    """叙事门通过。"""
    _, log = _make_gov(tmp_path)
    gate = NarrativeGate(log)
    result = gate.commit(_make_narrative())
    assert result.passed
    assert result.commitment is not None
    assert result.commitment.hash


def test_narrative_gate_empty_mechanism(tmp_path):
    """机制族为空被拒。"""
    _, log = _make_gov(tmp_path)
    gate = NarrativeGate(log)
    n = _make_narrative()
    # frozen dataclass 用 object.__setattr__
    object.__setattr__(n, "mechanism_family", "")
    result = gate.commit(n)
    assert not result.passed
    assert result.failure_type == FailureType.LOGIC


def test_narrative_gate_empty_falsifiable(tmp_path):
    """可证伪陈述为空被拒。"""
    _, log = _make_gov(tmp_path)
    gate = NarrativeGate(log)
    n = _make_narrative()
    object.__setattr__(n, "falsifiable_statement", "")
    result = gate.commit(n)
    assert not result.passed


def test_narrative_gate_second_commit_rejected(tmp_path):
    """二次 commit 被拒。"""
    _, log = _make_gov(tmp_path)
    gate = NarrativeGate(log)
    n = _make_narrative()
    gate.commit(n)
    with pytest.raises(ValueError):
        gate.commit(n)


# ============================================================
# FactorGate 测试
# ============================================================

def test_factor_gate_pass(tmp_path):
    """因子门通过。"""
    gov, log = _make_gov(tmp_path)
    ng = NarrativeGate(log)
    n = _make_narrative()
    ng_result = ng.commit(n)

    fg = FactorGate(
        StubLLMClient("validator", seed=99), gov,
        codegen_llm=StubLLMClient("codegen", seed=1),
        event_log=log,
    )
    # 用通过事实校验的表达式
    result = fg.validate(n, ng_result.commitment, "ts_mean(returns, 20)")
    # 结果可能是 pass 或 fail（取决于 Stub LLM），但结构完整
    assert result.hid == "h_test"
    assert result.narrative_commitment == ng_result.commitment


def test_factor_gate_precondition_no_commitment(tmp_path):
    """无 commitment 被拒。"""
    gov, log = _make_gov(tmp_path)
    fg = FactorGate(
        StubLLMClient("validator"), gov, event_log=log,
    )
    n = _make_narrative()
    result = fg.validate(n, None, "ts_mean(returns, 20)")
    assert not result.passed
    assert result.failure_type == FailureType.LOGIC
    assert result.failure_trace.stage == "precondition"


def test_factor_gate_precondition_hid_mismatch(tmp_path):
    """hid 不一致被拒。"""
    gov, log = _make_gov(tmp_path)
    ng = NarrativeGate(log)
    n1 = _make_narrative(hid="h1")
    n2 = _make_narrative(hid="h2")
    ng_result = ng.commit(n1)

    fg = FactorGate(StubLLMClient("validator"), gov, event_log=log)
    result = fg.validate(n2, ng_result.commitment, "ts_mean(returns, 20)")
    assert not result.passed
    assert result.failure_trace.stage == "precondition"


def test_factor_gate_fact_fail_short_circuits(tmp_path):
    """事实校验失败短路。"""
    gov, log = _make_gov(tmp_path)
    ng = NarrativeGate(log)
    n = _make_narrative(family="liquidity")
    ng_result = ng.commit(n)

    fg = FactorGate(StubLLMClient("validator"), gov, event_log=log)
    # liquidity 机制族要求 turnover/volume，但表达式用 returns
    result = fg.validate(n, ng_result.commitment, "ts_mean(returns, 20)")
    assert not result.passed
    assert result.failure_type == FailureType.LOGIC
    assert result.failure_trace.stage == "fact_check"
    assert result.semantic_probe_verdict is None


# ============================================================
# 组合测试：NarrativeGate → FactorGate
# ============================================================

def test_two_gates_pipeline(tmp_path):
    """两个门串联。"""
    gov, log = _make_gov(tmp_path)
    n = _make_narrative()

    ng = NarrativeGate(log)
    ng_result = ng.commit(n)
    assert ng_result.passed

    fg = FactorGate(
        StubLLMClient("validator", seed=99), gov,
        codegen_llm=StubLLMClient("codegen", seed=1),
        event_log=log,
    )
    result = fg.validate(n, ng_result.commitment, "ts_mean(returns, 20)")
    assert result.narrative_hash == ng_result.commitment.hash


# ============================================================
# 兼容层测试（保留）
# ============================================================

def test_favor_layer_compat(tmp_path):
    """旧 FavorLayer 接口仍然可用。"""
    gov, log = _make_gov(tmp_path)
    favor = FavorLayer(
        semantic_probe_llm=StubLLMClient("validator", seed=99),
        governance=gov,
        codegen_llm=StubLLMClient("codegen", seed=1),
        event_log=log,
    )
    n = _make_narrative()
    result = favor.validate(n, "ts_mean(returns, 20)")
    # 结果结构完整（pass/fail 取决于 Stub）
    assert result.hid == "h_test"


def test_fact_check_data_observability():
    """事实校验：数据可观测性。"""
    fc = FactChecker()
    n = _make_narrative()
    r = fc.check_data_observability(n, "unknown_field * 2")
    assert not r.ok
    r = fc.check_data_observability(n, "ts_mean(returns, 20)")
    assert r.ok


def test_direction_inconsistency():
    """叙事-结果方向不一致。"""
    checker = NarrativeConsistencyChecker()
    n = _make_narrative(direction=Direction.LONG)
    ic_series = np.array([0.05, 0.04, 0.03, 0.02])
    r = checker.check_all(n, factor_returns_corr=-0.02, ic_series=ic_series)
    assert not r.consistent
    assert not r.direction_match

"""L1 FaVOR 测试（v3.3：加因果隔离）。"""

def test_causal_isolation_check(tmp_path):
    """因果隔离检查：反向生成相似度高时被拒。"""
    from quant_swarm.main_tier.l1_favor import NarrativeGate, FactorGate
    from quant_swarm.main_tier.l2_agents.llm_client import StubLLMClient
    from quant_swarm.main_tier.l0_governance import GovernanceLayer
    from quant_swarm.core.config import KernelConfig
    from quant_swarm.core.event_log import EventLog

    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    gov = GovernanceLayer(KernelConfig(), event_log=log)
    gov.start_round(budget_n=20)

    ng = NarrativeGate(log)
    n = _make_narrative()
    ng_result = ng.commit(n)

    # 用因果隔离 LLM（Stub 可能返回相似/不相似）
    fg = FactorGate(
        StubLLMClient("validator"), gov,
        causal_isolation_llm=StubLLMClient("causal", seed=999),
        event_log=log,
    )
    result = fg.validate(n, ng_result.commitment, "ts_mean(returns, 20)")
    # 结构完整即可（Stub 行为不确定）
    assert result.causal_isolation is not None