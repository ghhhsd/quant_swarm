"""
完整流程端到端测试。

验证"最小内核 → shadow → 消融"完整链路。
"""
import pytest

from quant_swarm.orchestration.run_min_kernel import run_min_kernel
from quant_swarm.orchestration.run_shadow import run_shadow
from quant_swarm.orchestration.run_ablation import run_ablation


def test_run_min_kernel(tmp_event_log, ):
    result = run_min_kernel(n_days=400, n_assets=20, verbose=False, event_log=tmp_event_log)
    assert result["kernel_result"].n_tested > 0
    assert result["panel"] is not None
    assert result["gov"] is not None


def test_run_shadow(tmp_event_log, ):
    result = run_shadow(n_days=400, n_assets=20, event_log=tmp_event_log)
    assert "c1_summary" in result
    assert "c3_decision" in result
    assert "c5_summary" in result
    assert "c6_result" in result


def test_run_ablation(tmp_event_log, ):
    result = run_ablation(n_days=400, n_assets=20, event_log=tmp_event_log)
    assert "report" in result
    report = result["report"]
    assert report.baseline.n_rounds >= 1
    assert len(report.layer_reports) >= 1