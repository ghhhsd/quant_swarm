"""Shadow 输出测试（v3.3：只写不读）。"""
import pytest
from quant_swarm.candidate_tier.shadow_output import ShadowOutput, ShadowRecord


def test_write_and_aggregate():
    shadow = ShadowOutput()
    shadow.write("f1", {"flagged": True, "metric": 0.5})
    shadow.write("f2", {"flagged": False, "metric": 0.3})
    agg = shadow.get_aggregate()
    assert agg.n_total == 2
    assert agg.n_flagged == 1
    assert agg.flag_rate == 0.5
    assert agg.mean_metric == pytest.approx(0.4)


def test_read_forbidden():
    shadow = ShadowOutput()
    shadow.write("f1", {"flagged": True})
    with pytest.raises(PermissionError) as exc_info:
        shadow.read("f1")
    assert "不可被主干读取" in str(exc_info.value)


def test_shadow_record_carries_window_and_threshold():
    shadow = ShadowOutput()
    shadow.write("f1", ShadowRecord(
        fid="f1", expression="ts_mean(returns, 20)",
        started_at="2026-01-01", ends_at="2026-02-01",
        threshold=0.3, net_sharpe=0.5, flagged=True, metric=0.5,
    ))
    agg = shadow.get_aggregate()
    assert agg.n_total == 1
    assert agg.n_flagged == 1
    assert agg.mean_metric == pytest.approx(0.5)
