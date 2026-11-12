"""Shadow 输出测试（v3.3：只写不读）。"""
import pytest
from candidate_tier.shadow_output import ShadowOutput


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