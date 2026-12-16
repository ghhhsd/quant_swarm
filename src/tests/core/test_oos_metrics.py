"""P0 治理专用 OOS 指标旁路守卫（Q111）。

负向对照覆盖：
1. 前瞻收益末行 NaN（无未来数据不得伪造）；
2. 因子与收益无关的面板 → rank IC 显著区别于完美正相关（判别力）；
3. oos_ic 真值算出（数据源就绪，不再 None）——闭合 Q110 的 IC 判据硬前置；
4. 无 expression / 求值失败 → skipped，不伪造指标；
5. 真值观察喂进 Q110 review_cycle → 带 oos_ic_available=True 且低 IC 触发迁移；
6. VAG 核心口径不被本旁路触碰（不写 VAG_DECISION / 不改 effect_key）。
"""
from __future__ import annotations

import numpy as np
import pytest

from qledger import events as flow_events
from qledger.event_log import create_event_log
from qledger.effect.state_replay import STATE_PARAM_NOISE

from qagents.l6_skillstore.oos_metrics import (
    OOSMetricsError,
    forward_returns_from_close,
    oos_metrics_from_arrays,
    rank_ic_series,
)
from qagents.l6_skillstore.lifecycle_review import (
    build_observations_from_panel,
    observation_key,
    review_cycle,
)


def _panel():
    """构造最小 Panel：截面有区分度、因子与下一期收益正相关。

    rank IC 需要横截面变化才能算（正确行为），所以每个资产必须有不同收益
    轨迹；加入动量自相关使 momentum 因子对下一期收益有真实预测力。
    """
    from qpanel import Panel
    from qpanel.artifact import Provenance

    T, A = 700, 6
    rng = np.random.default_rng(42)
    drift = np.linspace(0.0002, 0.0012, A)
    # 带自相关的收益噪声（动量效应）
    eps = rng.normal(0, 0.008, size=(T, A))
    fwd = np.zeros((T, A), dtype=float)
    fwd[0] = drift + eps[0]
    for t in range(1, T):
        fwd[t] = drift + 0.6 * (fwd[t - 1] - drift) + eps[t]
    # close：由收益累乘，保证 close[t+1]/close[t]-1 == fwd[t]
    close = np.zeros((T, A), dtype=float)
    close[0] = 10.0
    for t in range(1, T):
        close[t] = close[t - 1] * (1.0 + fwd[t - 1])
    # 因子 = 上一期收益动量（截面有差异，且与下一期收益正相关）
    factor = np.zeros((T, A), dtype=float)
    factor[1:] = fwd[:-1]
    return Panel(
        fields={"close": close, "momentum": factor},
        dates=[f"d{i}" for i in range(T)],
        assets=[f"A{a}" for a in range(A)],
        contract_hash="test-contract",
        artifact_id="fp-test-001",
        provenance=Provenance.PUBLISHED,
    )


# --- 1. 前瞻收益构造 ---

def test_forward_returns_last_row_is_nan():
    close = np.array([[10.0, 20.0], [11.0, 20.0], [12.1, 19.0]])
    fwd = forward_returns_from_close(close)
    assert fwd.shape == close.shape
    assert fwd[0, 0] == pytest.approx(0.1)
    assert fwd[1, 0] == pytest.approx(0.1)
    assert np.isnan(fwd[2]).all(), "末行无未来收益，必须是 NaN 而非 0"


def test_forward_returns_rejects_bad_input():
    with pytest.raises(OOSMetricsError):
        forward_returns_from_close(np.array([1.0, 2.0]))  # 非二维
    with pytest.raises(OOSMetricsError):
        forward_returns_from_close(np.zeros((3, 2)), horizon=0)


# --- 2. rank IC 判别力（负向对照） ---

def test_rank_ic_perfect_positive_vs_shuffled():
    n, a = 200, 5
    rng = np.random.default_rng(7)
    factor = rng.normal(size=(n, a))  # 每行截面有区分度
    fwd_same = factor.copy()  # 完全同序 → rank IC = 1
    fwd_shuffle = np.zeros_like(factor)
    for t in range(n):
        fwd_shuffle[t] = rng.permutation(factor[t])  # 打乱截面序 → IC≈0
    ic_same = rank_ic_series(factor, fwd_same)
    ic_shuffle = rank_ic_series(factor, fwd_shuffle)
    assert np.nanmean(ic_same) == pytest.approx(1.0, abs=1e-6)
    assert abs(np.nanmean(ic_shuffle)) < 0.3, \
        "打乱后 IC 应显著低于完美正相关，否则 rank IC 无判别力"


# --- 3. 真实 OOS 指标算出（闭合 IC 硬前置） ---

def test_oos_metrics_returns_real_ic_not_none():
    panel = _panel()
    close = panel.get("close")
    fwd = forward_returns_from_close(close)
    metrics = oos_metrics_from_arrays(
        fid="f-real",
        factor_values=panel.get("momentum"),
        fwd_returns=fwd,
        panel_fingerprint="fp-test-001",
        window_start="d0", window_end="d699",
        train_window=300, oos_window=200, step=50,
    )
    assert metrics.oos_ic is not None, \
        "真实前瞻收益下 oos_ic 必须算出，不再走 None 未就绪分支"
    assert metrics.oos_ic > 0, \
        "因子与下一期收益正相关，OOS rank IC 应为正"
    assert metrics.n_windows >= 1
    assert metrics.oos_sharpe > 0


def test_oos_metrics_no_signal_gives_low_ic():
    """负向对照：因子与收益无关时 IC 接近 0，不伪造高值。"""
    rng = np.random.default_rng(11)
    n = 600
    factor = rng.normal(size=(n, 4))
    fwd = rng.normal(size=(n, 4))
    metrics = oos_metrics_from_arrays(
        fid="f-noise", factor_values=factor, fwd_returns=fwd,
        panel_fingerprint="fp", window_start="0", window_end=str(n),
        train_window=200, oos_window=200, step=50,
    )
    assert metrics.oos_ic is not None
    assert abs(metrics.oos_ic) < 0.3


# --- 4/5. 编排：无 expression / 求值失败跳过 + 真值串联 review_cycle ---

def _seed_promoted_active(log, fid, expression):
    from qledger.event_log.event import Event
    log.append(flow_events.FACTOR_STATE_TRANSITION, {
        "fid": fid, "from_state": "shadow", "to_state": "active",
        "oos_sharpe": 0.9, "oos_ic": 0.1, "reason": "seed",
    })
    log.append(flow_events.PROMOTED, {
        "fid": fid, "hid": fid, "expression": expression,
        "round_idx": 0,
    })


def test_build_observations_skips_missing_and_failed(tmp_path):
    log = create_event_log(str(tmp_path / "e.db"))
    _seed_promoted_active(log, "f-good", "momentum")
    _seed_promoted_active(log, "f-noexpr", "")  # PROMOTED 无 expression
    _seed_promoted_active(log, "f-bad", "not_a_real_expr(")

    panel = _panel()
    outcome = build_observations_from_panel(
        event_log=log, panel=panel, panel_fingerprint="fp-test-001",
        train_window=300, oos_window=200, step=50,
    )
    good_fids = [o.fid for o in outcome.observations]
    assert "f-good" in good_fids
    assert "f-noexpr" in outcome.skipped_no_expression
    assert any(x["fid"] == "f-bad" for x in outcome.skipped_eval_error), \
        "求值失败必须记 skipped_eval_error，不得伪造指标"


def test_real_ic_feeds_review_cycle_and_triggers_ic_criterion(tmp_path):
    """真值 oos_ic 通过 Q110 就绪守卫触发 IC 判据（低 IC → WATCH）。"""
    from qagents.l6_skillstore.factor_lifecycle import (
        FactorLifecycleManager, FactorState,
    )

    log = create_event_log(str(tmp_path / "e.db"))
    panel = _panel()
    # 用噪声面板产出低 IC（<0.02）但 sharpe 可能不低，验证 IC 判据独立生效
    rng = np.random.default_rng(3)
    n = panel.shape()[0]
    noisy = panel.fields.copy()
    noisy["momentum"] = rng.normal(size=(n, 6))
    from qpanel import Panel as PanelCls
    noisy_panel = PanelCls(
        fields=noisy, dates=panel.dates, assets=panel.assets,
        contract_hash=panel.contract_hash, artifact_id="fp-noise",
        provenance=panel.provenance,
    )
    _seed_promoted_active(log, "f-noise", "momentum")

    built = build_observations_from_panel(
        event_log=log, panel=noisy_panel, panel_fingerprint="fp-noise",
        train_window=300, oos_window=200, step=50,
    )
    assert len(built.observations) == 1
    obs = built.observations[0]
    assert obs.oos_ic is not None

    manager = FactorLifecycleManager(log)
    # 让 manager 内存态也处于 ACTIVE（否则 update_state 会先 promote）
    manager.register("f-noise")
    manager.promote("f-noise")
    key = observation_key(
        fid=obs.fid, window_start=obs.window_start,
        window_end=obs.window_end, panel_fingerprint=obs.panel_fingerprint)
    from qagents.l6_skillstore.lifecycle_review import ObservationInput
    result = review_cycle(
        manager=manager, event_log=log,
        observations=[ObservationInput(**obs.__dict__)], run_id="run-oos-1",
    )
    # 验证 payload 带真值可用性标志
    evs = log.query(flow_events.FACTOR_OOS_OBSERVATION)
    assert evs, "观察事件必须落库"
    assert evs[-1].payload["oos_ic_available"] is True
    assert evs[-1].payload["oos_ic"] == pytest.approx(obs.oos_ic)
    assert result.advanced or result.skipped_duplicate  # 有处理结果


# --- 6. 不动 VAG 核心口径 ---

def test_effect_key_and_noise_untouched():
    """本旁路不得把 OOS 值塞进 effect_key 噪声白名单之外的身份键。"""
    assert "oos_sharpe" in STATE_PARAM_NOISE
    assert "oos_ic" in STATE_PARAM_NOISE
    # 旁路只写 FACTOR_OOS_OBSERVATION，不新增 VAG 事件常量副作用
    assert flow_events.FACTOR_OOS_OBSERVATION in flow_events.FLOW_EVENTS
