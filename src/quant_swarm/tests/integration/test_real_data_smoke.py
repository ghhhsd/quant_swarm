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


def test_d7_end_to_end_real_data():
    from quant_swarm.core.event_log import GLOBAL_EVENT_LOG
    from quant_swarm.orchestration.run_min_kernel import run_min_kernel

    # 事件落全局 SQLite events.db（GLOBAL_EVENT_LOG 在 import 时绑定，不可替换）。
    # 用调用前后 round_started 计数差，证明本次运行产生了可回查事件。
    before = len(GLOBAL_EVENT_LOG.query("round_started"))
    result = run_min_kernel(
        n_days=1200, n_assets=50,
        data_source="l1_multi", verbose=False,
    )
    after = GLOBAL_EVENT_LOG.query("round_started")

    # 端到端跑完
    assert result["data_source"] == "l1_multi"
    assert result["data_version_hash"], "真实数据版本哈希缺失"
    kr = result["kernel_result"]
    assert kr.n_tested > 0 and kr.n_admitted > 0
    assert result["panel"] is not None

    # 事件可回查：本次运行新增 round_started 事件
    assert len(after) > before, "端到端未落本次运行的 round_started 事件"
    started = after[-1]
    assert started.payload.get("round_idx") is not None
