"""
完整流程（所有层）。

研究侧入口：只接受 Panel；数据来源与口径由组合根在生产侧固化为产物。
"""
from quant_panel import Panel, ResearchMode

from quant_swarm.core.research_mode import assert_formal
from quant_swarm.orchestration.run_min_kernel import run_min_kernel
from quant_swarm.orchestration.run_shadow import run_shadow
from quant_swarm.orchestration.run_ablation import run_ablation
from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.core.run_identity import RunIdentity


def run_full(panel: Panel, *, mode: ResearchMode,
             event_log: SqliteEventLog,
             identity: RunIdentity | None = None):
    """完整流程：最小内核 → shadow → 消融。

    mode：完整流程内含消融（可证伪基线与晋升），探索态**硬拒**。
    event_log：一次完整运行唯一的 SQLite 事实源，必须由入口显式创建。
    identity：顶层 run 身份（可选，缺省按 panel 身份创建）——一次 full run
    三条 kernel 调用共用同一 run_id，`RESEARCH_MODE_ENTERED` 只写一条。
    """
    assert_formal(mode, "完整流程")
    if identity is None:
        identity = RunIdentity.create(
            mode=mode, data_fingerprint=panel.artifact_id)
    elif identity.mode is not mode:
        from quant_panel import ResearchModeViolation
        raise ResearchModeViolation(
            "顶层运行身份 mode 与 run_full 声明不一致")

    print("=" * 60)
    print("量化科研多 Agent 自主进化系统 — 完整流程")
    print("=" * 60)

    print("\n[阶段 1] 最小内核 + 组合层 PnL")
    print("-" * 60)
    kernel_result = run_min_kernel(panel, mode=mode, event_log=event_log,
                                   identity=identity)

    print("\n[阶段 2] 候选层 shadow mode 并行")
    print("-" * 60)
    shadow_result = run_shadow(panel, mode=mode, event_log=event_log,
                               identity=identity)

    print("\n[阶段 3] 消融与可证伪基准")
    print("-" * 60)
    ablation_result = run_ablation(panel, mode=mode, event_log=event_log,
                                   identity=identity)

    print("\n" + "=" * 60)
    print("完整流程结束")
    print("=" * 60)

    return {
        "kernel": kernel_result,
        "shadow": shadow_result,
        "ablation": ablation_result,
        "run_id": identity.run_id,
    }
