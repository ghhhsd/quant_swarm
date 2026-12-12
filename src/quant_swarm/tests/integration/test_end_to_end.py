"""
完整流程端到端测试。

验证"最小内核 → shadow → 消融"完整链路。
研究入口只接受 Panel：数据来源由组合根（artifact_panel fixture）在生产侧固化。
"""
from quant_panel import ResearchMode
from quant_swarm.orchestration.run_min_kernel import run_min_kernel
from quant_swarm.orchestration.run_shadow import run_shadow
from quant_swarm.orchestration.run_ablation import run_ablation


def test_run_min_kernel(artifact_panel, tmp_event_log):
    result = run_min_kernel(artifact_panel, verbose=False,
                            mode=ResearchMode.FORMAL, event_log=tmp_event_log)
    assert result["kernel_result"].n_tested > 0
    assert result["panel"] is artifact_panel
    assert result["gov"] is not None
    assert result["artifact_id"] == artifact_panel.artifact_id


def test_run_shadow(artifact_panel, tmp_event_log):
    result = run_shadow(artifact_panel, mode=ResearchMode.FORMAL,
                        event_log=tmp_event_log)
    assert "c1_summary" in result
    assert "c3_decision" in result
    assert "c5_summary" in result
    assert "c6_result" in result


def test_run_ablation(artifact_panel, tmp_event_log):
    result = run_ablation(artifact_panel, mode=ResearchMode.FORMAL,
                          event_log=tmp_event_log)
    assert "report" in result
    report = result["report"]
    assert report.baseline.n_rounds >= 1
    assert len(report.layer_reports) >= 1
