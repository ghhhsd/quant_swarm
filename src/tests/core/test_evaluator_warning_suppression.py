"""evaluator 层空切片警告抑制守卫。

真机治理旁路（Q111 P0）在真实 fused 面板上跑时，停牌 / 无数据日产生全 NaN
截面行，nanmean/nanstd 会发两条 RuntimeWarning 噪声。本批把抑制集中在
evaluator 层（factor_eval.suppress_empty_slice_warnings），建仓层复用。

覆盖：
1. zscore() 表达式求值遇全 NaN 截面行 → 无 "Mean of empty slice" / "Degrees of freedom" 警告；
2. PositionBuilder.build(batch) 同场景无噪声；
3. 抑制不改数值：结果与裸 nanmean/nanstd 逐元素一致（含 NaN 行）；
4. 负向对照：其它 RuntimeWarning 不被误静默；
5. 作用域还原：with 退出后过滤器恢复。
"""
from __future__ import annotations

import warnings

import numpy as np

from qdata import generate_synthetic_data, PanelBuilder
from qkernel.backtest import FactorEvaluator, PositionBuilder
from qkernel.backtest.factor_eval import suppress_empty_slice_warnings


def _panel_with_all_nan_row():
    df = generate_synthetic_data(120, 10, seed=3)
    panel = PanelBuilder().build(df)
    f = panel.fields["returns"].copy()
    f[10, :] = np.nan  # 整行全 NaN：停牌截面
    f[11, 2:] = np.nan  # 部分 NaN 行
    panel.fields["f"] = f
    return panel


def _caught(cb):
    """捕获 cb 内的全部警告，返回 message 文本列表。"""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        cb()
    return [str(w.message) for w in caught]


def test_zscore_expression_no_empty_slice_warning():
    """正向：zscore() 求值遇全 NaN 截面行不发两条已知警告。"""
    panel = _panel_with_all_nan_row()
    ev = FactorEvaluator(panel)

    msgs = _caught(lambda: ev.evaluate("zscore(f)"))
    assert not any("Mean of empty slice" in m for m in msgs)
    assert not any("Degrees of freedom" in m for m in msgs)


def test_position_builder_no_empty_slice_warning():
    """正向：建仓路径（治理旁路的另一处噪声源）同样干净。"""
    panel = _panel_with_all_nan_row()
    fv = FactorEvaluator(panel).evaluate("f")  # 含全 NaN 行
    builder = PositionBuilder()

    single = []
    def _run_single():
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            builder.build(fv)
        single.extend(str(w.message) for w in caught)

    _run_single()
    assert not any("Mean of empty slice" in m or "Degrees of freedom" in m
                   for m in single)

    # 批量口径同样干净
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        builder.build_batch(np.stack([fv, fv], axis=0))
    assert not any("Mean of empty slice" in str(w.message)
                   or "Degrees of freedom" in str(w.message) for w in caught)


def test_suppression_does_not_change_values():
    """抑制只静默警告，不改数值：全 NaN 行仍 NaN，有效行逐元素一致。"""
    panel = _panel_with_all_nan_row()
    ev = FactorEvaluator(panel)
    got = ev.evaluate("zscore(f)")
    x = panel.fields["f"]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        m = np.nanmean(x, axis=1, keepdims=True)
        s = np.nanstd(x, axis=1, keepdims=True)
        expected = (x - m) / (s + 1e-9)
    np.testing.assert_allclose(got, expected, equal_nan=True)
    assert np.isnan(got[10]).all(), "全 NaN 行仍须为 NaN，不得被填 0"


def test_other_runtime_warnings_not_suppressed():
    """负向对照：只静默两条精确消息，其它 RuntimeWarning 照常可见。"""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        with suppress_empty_slice_warnings():
            warnings.warn("unrelated warning must survive", RuntimeWarning)
            np.nanmean(np.full((1, 3), np.nan), axis=1)  # 命中抑制
    msgs = [str(w.message) for w in caught]
    assert any("unrelated warning must survive" in m for m in msgs), \
        "非目标警告不得被误静默"
    assert not any("Mean of empty slice" in m for m in msgs), \
        "目标消息必须被静默"


def test_filter_restored_after_context():
    """作用域守卫：with 退出后 warnings 过滤器自动还原。"""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        with suppress_empty_slice_warnings():
            np.nanmean(np.full((1, 3), np.nan), axis=1)
        np.nanmean(np.full((1, 3), np.nan), axis=1)  # 块外应重新告警
    msgs = [str(w.message) for w in caught]
    assert sum("Mean of empty slice" in m for m in msgs) == 1, \
        "抑制仅限 with 块内，块外须恢复告警"
