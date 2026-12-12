"""激活口径视图测试（v2 §3 分歧 3 深化：口径切换是一等显式事件）。

约束不变量 + 负向对照：
1. data_version 由口径组合派生，切口径（adjust_mode qfq→hfq）必变。
2. 视图切换 → data_version 变 → 进 ExperimentAnchor → experiment_id 变
   （锚点联动：切口径即换锚点、切评分段，防「切 hfq 后分数变好」误读）。
3. 空口径退化为稳定哨兵 data_version（「无口径」本身是可区分的数据版本）。
4. 重复维度被拒（一个维度只能有一个激活值）。
5. 负向对照：同口径不同字段顺序 → data_version 相同（规范化哈希，顺序无关）。
"""
import pytest

from quant_panel import (
    CaliberField, CaliberView, activate_caliber,
    CALIBER_ADJUST_MODE, CALIBER_SOURCE_ID, CALIBER_COVERAGE,
)


def test_data_version_drifts_on_caliber_change():
    qfq = activate_caliber((
        CaliberField(name=CALIBER_ADJUST_MODE, value="qfq"),
        CaliberField(name=CALIBER_SOURCE_ID, value="fused"),
    ))
    hfq = activate_caliber((
        CaliberField(name=CALIBER_ADJUST_MODE, value="hfq"),
        CaliberField(name=CALIBER_SOURCE_ID, value="fused"),
    ))
    assert qfq.data_version() != hfq.data_version()
    # 切的是 adjust_mode 的激活值，维度名不变
    assert qfq.get(CALIBER_ADJUST_MODE) == "qfq"
    assert hfq.get(CALIBER_ADJUST_MODE) == "hfq"


def test_view_switch_drifts_experiment_anchor():
    """锚点联动：视图切换 → data_version 变 → experiment_id 变。"""
    from quant_swarm.core.experiment_anchor import ExperimentAnchor

    def _anchor(view):
        return ExperimentAnchor(
            data_version=view.data_version(),
            code_version="v6.24",
            provider="openai", model="gpt-4o",
            prompt_hash="p", threshold_version="t1", seed=1,
        )

    qfq = activate_caliber((
        CaliberField(name=CALIBER_ADJUST_MODE, value="qfq"),))
    hfq = activate_caliber((
        CaliberField(name=CALIBER_ADJUST_MODE, value="hfq"),))

    a_qfq = _anchor(qfq)
    a_hfq = _anchor(hfq)
    # 切口径 → 换锚点：experiment_id 必变，评分切段
    assert a_qfq.experiment_id != a_hfq.experiment_id


def test_empty_caliber_has_stable_sentinel_data_version():
    empty = activate_caliber(())
    assert empty.data_version() != ""
    # 确定性：两次空口径 → 同一哨兵
    assert empty.data_version() == activate_caliber(()).data_version()


def test_duplicate_dimension_rejected():
    with pytest.raises(ValueError):
        activate_caliber((
            CaliberField(name=CALIBER_ADJUST_MODE, value="qfq"),
            CaliberField(name=CALIBER_ADJUST_MODE, value="hfq"),
        ))


def test_order_independent_hash():
    """负向对照：同口径不同声明顺序 → data_version 相同（规范化哈希）。"""
    a = activate_caliber((
        CaliberField(name=CALIBER_ADJUST_MODE, value="hfq"),
        CaliberField(name=CALIBER_SOURCE_ID, value="fused"),
    ))
    b = activate_caliber((
        CaliberField(name=CALIBER_SOURCE_ID, value="fused"),
        CaliberField(name=CALIBER_ADJUST_MODE, value="hfq"),
    ))
    assert a.data_version() == b.data_version()


def test_coverage_dimension_drifts_data_version():
    """coverage（截面宽度）也是口径维度：扩池 → data_version 变。"""
    narrow = activate_caliber((
        CaliberField(name=CALIBER_COVERAGE, value="30"),))
    wide = activate_caliber((
        CaliberField(name=CALIBER_COVERAGE, value="5583"),))
    assert narrow.data_version() != wide.data_version()
