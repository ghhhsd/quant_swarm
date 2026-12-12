"""真实数据端到端冒烟（D7 判据）。

门控：REAL_DATA_SMOKE=1 才运行（真实 fused 数据、耗时数秒，不进默认基线）。

    REAL_DATA_SMOKE=1 pytest src/quant_swarm/tests/integration/test_real_data_smoke.py -q

判据出处：docs/real_llm_onboarding_plan.md §D D7。
重要事实（与文档初稿的偏差）：run_min_kernel 是**确定性内核**（MinimalKernel），
不经 LLM——D7 的"真实 LLM 驱动"在当前实现下退化为"真实数据驱动"。
本测试按实现事实验证：真实数据跑完 + 事件可回查 + 无未捕获异常。
"""
import os

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("REAL_DATA_SMOKE") != "1",
    reason="真实数据冒烟：REAL_DATA_SMOKE=1 时运行（需 D:/quant_data 落盘）",
)


def test_d7_end_to_end_real_data(tmp_path):
    from quant_panel import ResearchMode
    from quant_ingest import (
        DataLayout, ParquetArtifactStore, build_panel_artifact,
        DEFAULT_BASE_SOURCE_ID,
    )
    from quant_swarm.core.event_log import create_event_log
    from quant_swarm.orchestration.run_min_kernel import run_min_kernel

    # 组合根：显式创建唯一 SQLite 事实源；生产侧物化产物，研究侧钉版本打开。
    event_log = create_event_log(tmp_path / "d7_smoke.db")
    store = ParquetArtifactStore(DataLayout(), event_log=event_log)
    artifact = build_panel_artifact(
        store, name="panel_real", base_source_id=DEFAULT_BASE_SOURCE_ID,
    )
    panel = store.open("panel_real", artifact.version)

    result = run_min_kernel(panel, verbose=False, mode=ResearchMode.FORMAL,
                            event_log=event_log)
    after = event_log.query("round_started")

    # 端到端跑完
    assert result["artifact_id"] == artifact.version
    kr = result["kernel_result"]
    assert kr.n_tested > 0 and kr.n_admitted > 0
    assert result["panel"] is panel

    # 事件可回查：本次运行在显式注入的事实源中落了 round_started 事件
    assert after, "端到端未落本次运行的 round_started 事件"
    started = after[-1]
    assert started.payload.get("round_idx") is not None
