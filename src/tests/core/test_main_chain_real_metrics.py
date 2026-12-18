"""R1/R2（Q120）主链真实指标口径守卫。

负向对照覆盖：
1. 真实正价格面板 → 真实 OOS 指标（sharpe>0、rank IC>0、末行前瞻收益 NaN）；
2. 合成伪 close（含负值）→ 守卫拒绝，compute 返回 None（零行为变更）；
3. _compute_metrics：真实面板 real_metrics=True 且用真实 sharpe，
   合成面板 real_metrics=False 且 ic 沿用旧恒零近似；
4. 门控接线：真实口径下 net_returns/fwd_returns 是一维/二维真实序列（spy gate）；
5. replay 纪律不变：oos_sharpe/oos_ic 仍在 STATE_PARAM_NOISE，effect_key 不动；
6. 不改 trial 记账：BACKTESTED 事件形状不变（真实口径只换数值来源）。
"""
from __future__ import annotations

import numpy as np
import pytest

from qagents.l6_skillstore.main_chain_metrics import (
    MainChainMetrics,
    compute_main_chain_metrics,
    _is_real_price_panel,
)
from qagents.l6_skillstore.oos_metrics import forward_returns_from_close
from qledger.effect.state_replay import STATE_PARAM_NOISE


def _real_panel(T=820, A=6, seed=42):
    """真实价格面板：close 为正、由带自相关收益累乘，动量因子对下期收益有预测力。"""
    from qpanel import Panel
    from qpanel.artifact import Provenance

    rng = np.random.default_rng(seed)
    drift = np.linspace(0.0002, 0.0012, A)
    eps = rng.normal(0, 0.008, size=(T, A))
    fwd = np.zeros((T, A), dtype=float)
    fwd[0] = drift + eps[0]
    for t in range(1, T):
        fwd[t] = drift + 0.6 * (fwd[t - 1] - drift) + eps[t]
    close = np.zeros((T, A), dtype=float)
    close[0] = 10.0
    for t in range(1, T):
        close[t] = close[t - 1] * (1.0 + fwd[t - 1])
    factor = np.zeros((T, A), dtype=float)
    factor[1:] = fwd[:-1]
    return Panel(
        fields={"close": close, "momentum": factor},
        dates=[f"d{i}" for i in range(T)],
        assets=[f"A{a}" for a in range(A)],
        contract_hash="real-test",
        artifact_id="real-fp-001",
        provenance=Provenance.PUBLISHED,
    )


def _synthetic_panel(T=200, A=8, seed=7):
    """合成伪面板：close = normal(0, 0.01) 含负值，与主链既有测试一致。"""
    from qkernel.backtest import PanelData

    rng = np.random.default_rng(seed)
    fields = {k: rng.normal(0, 0.01, (T, A))
              for k in ("returns", "close", "volume", "turnover")}
    return PanelData(
        fields=fields, dates=[str(i) for i in range(T)],
        assets=[f"a{i}" for i in range(A)], contract_hash="syn-test",
    )


# --- 1/2. 真实口径守卫（负向对照） ---

def test_real_price_panel_guard():
    p = _real_panel()
    assert _is_real_price_panel(p.get("close"), p.get("momentum")) is True


def test_synthetic_close_rejected_by_guard():
    p = _synthetic_panel()
    close = p.get("close")
    assert bool(np.any(close <= 0)), "合成面板必须含非正价格，才能构成负向对照"
    assert _is_real_price_panel(close, np.ones_like(close)) is False


def test_compute_returns_none_on_synthetic_panel():
    p = _synthetic_panel()
    factor = p.get("close") * 0 + 1.0
    assert compute_main_chain_metrics(
        factor_values=factor, panel=p) is None, "合成面板不得启用真实口径"


# --- 1. 真实指标数值正确 ---

def test_real_metrics_are_nonzero_and_forward_aligned():
    p = _real_panel()
    out = compute_main_chain_metrics(
        factor_values=p.get("momentum"), panel=p,
        train_window=300, oos_window=200, step=50,
    )
    assert isinstance(out, MainChainMetrics)
    assert out.n_obs == p.shape()[0]
    assert out.oos_sharpe > 0, "动量因子对下期收益有预测力，组合 Sharpe 应为正"
    assert out.oos_ic > 0, "真实 rank IC 应为正"
    assert out.net_returns.ndim == 1 and out.net_returns.shape == (p.shape()[0],)
    assert out.fwd_returns.shape == p.shape()
    # 末行前瞻收益 NaN（无未来数据不得伪造）
    assert np.isnan(out.fwd_returns[-1]).all()


def test_real_sharpe_differs_from_degenerate_zero():
    """真实口径不得落在旧恒零近似上。"""
    p = _real_panel()
    out = compute_main_chain_metrics(
        factor_values=p.get("momentum"), panel=p,
        train_window=300, oos_window=200, step=50,
    )
    arr = p.get("momentum")
    degenerate = float(np.nanmean(arr - arr.mean(axis=1, keepdims=True)))
    assert abs(degenerate) < 1e-8
    assert abs(out.oos_sharpe - degenerate * 3.0) > 1e-6


# --- 3. _compute_metrics 集成：真实 vs 合成 ---

def test_compute_metrics_real_vs_synthetic():
    from qorchestrator.orchestrator import Orchestrator

    real = Orchestrator._compute_metrics("momentum", _real_panel())
    assert real.real_metrics is True
    assert real.sharpe > 0 and real.ic > 0
    assert real.net_returns is not None and real.net_returns.ndim == 1

    syn = Orchestrator._compute_metrics("momentum", _synthetic_panel())
    assert syn.real_metrics is False
    assert syn.net_returns is None
    assert abs(syn.ic) < 1e-8, "合成面板沿用旧恒零近似（零行为变更）"


# --- 4. 门控接线：真实序列形状正确（spy gate） ---

def test_gate_receives_real_1d_returns(tmp_path):
    from qagents.l5_vag.gate import VaGGate
    from qorchestrator.orchestrator import Orchestrator
    from qledger.config import KernelConfig
    from qagents.l0_governance import GovernanceLayer
    from qledger.event_log import SqliteEventLog
    from qagents.l1_favor import (
        Narrative, NarrativeCommitter, Direction, DecayPattern,
    )

    captured = {}

    class _SpyGate(VaGGate):
        def evaluate(self, **kwargs):
            captured.update(kwargs)
            return super().evaluate(**kwargs)

    # 只验证接线拿到正确形状，不推进完整 Saga：直接构造最小 ctx 调私有门控步骤
    log = SqliteEventLog(str(tmp_path / "e.db"))
    gov = GovernanceLayer(KernelConfig(), event_log=log)
    gov.start_round(budget_n=50, triggered_by="test")
    gate = _SpyGate(gov, lambda codes: 0.5, event_log=log)
    p = _real_panel()
    m = Orchestrator._compute_metrics("momentum", p)
    commitment = NarrativeCommitter(log).commit(Narrative(
        hid="h", mechanism_family="momentum", direction=Direction.LONG,
        conditions=["正常市场"], decay=DecayPattern.PERSISTENT,
        economic_logic="动量延续", falsifiable_statement="IC 不显著则证伪",
    ))
    ctx = {
        "batch_id": "b", "backtested": [{
            "hid": "h", "expression": "momentum", "metrics": m,
            "commitment": commitment, "regime_metrics": None,
        }], "admitted": [], "gate": gate,
        "factor_memory": None, "panel": p,
    }
    orch = Orchestrator(event_log=log, llm=None, panel=p, gate=gate)
    orch._l5_vag_gate(ctx)
    assert captured["net_returns"].ndim == 1
    assert captured["net_returns"].shape == (p.shape()[0],)
    assert captured["fwd_returns"].shape == p.shape()
    assert captured["forward_returns"] is captured["net_returns"]
    assert captured["n_obs_per_window"] == p.shape()[0]


# --- 5. replay 纪律不变 ---

def test_replay_noise_untouched():
    assert "oos_sharpe" in STATE_PARAM_NOISE
    assert "oos_ic" in STATE_PARAM_NOISE
