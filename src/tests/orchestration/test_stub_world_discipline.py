"""Q127 STUB 世界硬守卫接线（真实数据跑通测试发现）。

文档纪律「STUB 产物不计 N / 不晋升」此前只有 helper 与测试，主链
Orchestrator 未接线：真实 fused_all 的 STUB 跑出 promoted=1（模板因子
ts_mean(turnover, 20) 进 ACTIVE）且 trials counted_in_n=True。本文件锁定：
STUB 世界 trial 记 stub（永不计 N）→ 晋升一律 retracted 留痕。
"""
import numpy as np
import pytest

from qkernel.backtest import PanelData
from qledger.event_log import SqliteEventLog
from qllm import create_llm_client
from qagents.l2_agents.llm_client import StubLLMClient
from qagents.l5_vag.result import GateDecision
from qorchestrator.orchestrator import Orchestrator
from qops.runmode import RunMode, RuntimeMode


def _panel(seed=7, T=200, A=8):
    rng = np.random.default_rng(seed)
    fields = {
        k: rng.normal(0, 0.01, (T, A))
        for k in ("returns", "close", "volume", "turnover",
                  "pe_ratio", "market_cap")
    }
    return PanelData(
        fields=fields, dates=[str(i) for i in range(T)],
        assets=[f"a{i}" for i in range(A)], contract_hash="e2e-test",
    )


class _AllowAllGate:
    def evaluate(self, **kwargs):
        return GateDecision(admitted=True, fid=kwargs["fid"])


def _orchestrator(tmp_path, runtime_mode=None):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    llm = create_llm_client(
        event_log=log,
        stub_backend=StubLLMClient("stub", seed=1),
        snapshot_store=None,
    )
    return Orchestrator(
        event_log=log, llm=llm, panel=_panel(),
        gate=_AllowAllGate(), runtime_mode=runtime_mode,
    ), log


def test_stub_world_trials_not_counted_in_n(tmp_path):
    stub = RuntimeMode(mode=RunMode.STUB, note="test")
    o, log = _orchestrator(tmp_path, runtime_mode=stub)
    result = o.run(1, total_budget=2, manual_review_passed=True)

    assert result["gov"].get_trial_n(result["batch_id"]) == 0
    trials = log.query("trial_recorded")
    assert trials
    assert all(t.payload["counted_in_n"] is False for t in trials)
    # 叙事提出（PROPOSED）在叙事元数据生成之前记账，本身永不计 N；
    # 代理筛/编码/回测三条路径必须显式记 stub。
    screened = [t for t in trials
                if t.payload.get("screening_level") != "proposed"]
    assert screened
    assert all(t.payload["mode"] == "stub" for t in screened)


def test_stub_world_promotion_always_retracted(tmp_path):
    stub = RuntimeMode(mode=RunMode.STUB, note="test")
    o, log = _orchestrator(tmp_path, runtime_mode=stub)
    result = o.run(1, total_budget=2, manual_review_passed=True)

    assert result["promoted"] == []
    assert not log.query("promoted")
    assert not log.query("skill_committed")
    retracted = log.query("retracted")
    assert retracted
    assert all("STUB" in e.payload["reason"] for e in retracted)
    ended = log.query("shadow_ended")
    assert ended and all(e.payload["decision"] == "retracted" for e in ended)


def test_real_world_or_default_still_promotes(tmp_path):
    """负向对照：REAL 世界（或未注入 runtime_mode 的旧构造）晋升不受影响。"""
    real = RuntimeMode(mode=RunMode.REAL, note="test")
    o, log = _orchestrator(tmp_path, runtime_mode=real)
    result = o.run(1, total_budget=2, manual_review_passed=True)

    assert len(result["promoted"]) > 0
    assert log.query("promoted")
    trials = log.query("trial_recorded")
    assert any(t.payload["counted_in_n"] is True for t in trials)


def test_governance_accepts_stub_mode_even_when_research_mode_bound(tmp_path):
    """STUB 是硬降级：绑定 FORMAL 时显式 stub 允许（永不计 N）；反之仍拒。"""
    from qagents.l0_governance.governance import GovernanceLayer
    from qledger.trial_counter import ScreeningLevel
    from qpanel import ResearchMode

    log = SqliteEventLog(str(tmp_path / "gov.jsonl"))
    gov = GovernanceLayer(event_log=log, research_mode=ResearchMode.FORMAL)
    rec = gov.record_trial(
        "b1", "h1", 0.1, 252,
        screening_level=ScreeningLevel.BACKTESTED, mode="stub",
        consume_backtest=False)
    assert rec.mode == "stub" and rec.counted_in_n is False
    assert gov.get_trial_n("b1") == 0
