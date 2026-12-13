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
from quant_swarm.core.replay import ExecutionJournal
from quant_swarm.core.ops.run_lifecycle import (
    FULL_RUN_STAGES, PRODUCTION_STAGES, RunCheckpoint, RunPhase,
)


def run_full(panel: Panel, *, mode: ResearchMode,
             event_log: SqliteEventLog,
             identity: RunIdentity | None = None,
             checkpoint: RunCheckpoint | None = None,
             journal: ExecutionJournal | None = None):
    """完整流程：最小内核 → shadow → 消融。

    mode：完整流程内含消融（可证伪基线与晋升），探索态**硬拒**。
    event_log：一次完整运行唯一的 SQLite 事实源，必须由入口显式创建。
    identity：顶层 run 身份（可选，缺省按 panel 身份创建）——一次 full run
    三条 kernel 调用共用同一 run_id，`RESEARCH_MODE_ENTERED` 只写一条。
    checkpoint：run 级恢复点（Q49）。缺省时用 FULL_RUN_STAGES 新建并从
    MINE 起；重放时传 `RunCheckpoint.resume(event_log, recovered)` 从断点续跑。
    阶段完成落事件流（RUN_PHASE_COMPLETED，真相源唯一），不写独立文件。

    阶段映射：MINE=kernel / GRADE=shadow / PROMOTE=ablation；REFLECT 是
    L7 季度反思阶段，不属于一次 run_full（PRODUCTION_STAGES 亦不含）。
    journal：effect 级执行日志（可选，v6.27/Q63）。传入时透传给 MINE 阶段
    的 run_min_kernel，effect 结果落快照 + 跨阈值自动检查点；不传完全保持
    Q62 之前的行为。GRADE/PROMOTE 内部各自重建状态，本批不接收 journal。
    """
    assert_formal(mode, "完整流程")
    if identity is None:
        identity = RunIdentity.create(
            mode=mode, data_fingerprint=panel.artifact_id)
    elif identity.mode is not mode:
        from quant_panel import ResearchModeViolation
        raise ResearchModeViolation(
            "顶层运行身份 mode 与 run_full 声明不一致")

    if checkpoint is None:
        # 独立调用 run_full：阶段序列从 MINE 起（面板已就绪，组合根阶段不在本入口）
        checkpoint = RunCheckpoint(event_log, identity.run_id,
                                   stages=FULL_RUN_STAGES)
        checkpoint.start()
    elif checkpoint.run_id != identity.run_id:
        raise ValueError(
            "恢复点 run_id 与顶层身份不一致："
            f"{checkpoint.run_id} != {identity.run_id}")
    elif checkpoint.stages != list(PRODUCTION_STAGES) and \
            checkpoint.stages != list(FULL_RUN_STAGES):
        raise ValueError(
            f"run_full 只接受 PRODUCTION_STAGES / FULL_RUN_STAGES，"
            f"实际 stages={[p.value for p in checkpoint.stages]}")

    def _pending(phase: RunPhase) -> bool:
        """该阶段是否待跑（续跑时跳过已完成阶段）。

        各阶段自包含：shadow / ablation 内部各自调用 run_min_kernel 重建
        所需状态，跳过外层 kernel 阶段不会让后续阶段缺输入（已核查）。
        """
        cur = checkpoint.current_phase
        if cur is None:
            return False
        return (checkpoint.stages.index(phase)
                >= checkpoint.stages.index(cur))

    def _progress(phase: RunPhase, result: dict | None) -> dict:
        """阶段结果摘要（Q55）：只挂 JSON 可标量化的字段，随 RUN_PHASE_COMPLETED
        落事件流，供 `RunRecovery.recover` 只读重建。

        不挂整个结果对象（Panel / dataclass 不可序列化，且会把可丢弃的计算态
        固化进事实源）；摘要是「这次阶段跑出了什么」的最小充分描述。
        """
        if result is None:
            return {"phase": phase.value, "status": "skipped"}
        try:
            if phase is RunPhase.MINE:
                kr = result["kernel_result"]
                payload = {
                    "n_tested": kr.n_tested,
                    "n_admitted": kr.n_admitted,
                    "portfolio_sharpe": kr.portfolio.net_sharpe,
                    "portfolio_mdd": kr.portfolio.max_drawdown,
                }
            elif phase is RunPhase.GRADE:
                agg = result["shadow_aggregate"]
                payload = {
                    "n_total": agg.n_total,
                    "n_flagged": agg.n_flagged,
                    "flag_rate": agg.flag_rate,
                    "mean_metric": agg.mean_metric,
                }
            else:  # PROMOTE
                report = result["report"]
                payload = {
                    "final_states": dict(report.final_states),
                    "overall_sharpe_mean":
                        report.baseline.to_dict()["overall_sharpe_mean"],
                }
            import json
            json.dumps(payload)  # 可序列化守卫：挂不进去就显式失败，不静默降级
            return {"phase": phase.value, "status": "completed", "result": payload}
        except (KeyError, TypeError, AttributeError, ValueError) as exc:
            raise RuntimeError(
                f"阶段 {phase.value} 结果摘要构造失败（拒绝静默丢弃）：{exc}"
            ) from exc

    print("=" * 60)
    print("量化科研多 Agent 自主进化系统 — 完整流程")
    print("=" * 60)

    print("\n[阶段 1] 最小内核 + 组合层 PnL")
    print("-" * 60)
    if _pending(RunPhase.MINE):
        kernel_result = run_min_kernel(panel, mode=mode, event_log=event_log,
                                       identity=identity, journal=journal)
        checkpoint.mark_completed(
            RunPhase.MINE, progress=_progress(RunPhase.MINE, kernel_result))
    else:
        print("[断点续跑] MINE 已完成，跳过")
        kernel_result = None

    print("\n[阶段 2] 候选层 shadow mode 并行")
    print("-" * 60)
    if _pending(RunPhase.GRADE):
        shadow_result = run_shadow(panel, mode=mode, event_log=event_log,
                                   identity=identity)
        checkpoint.mark_completed(
            RunPhase.GRADE, progress=_progress(RunPhase.GRADE, shadow_result))
    else:
        print("[断点续跑] GRADE 已完成，跳过")
        shadow_result = None

    print("\n[阶段 3] 消融与可证伪基准")
    print("-" * 60)
    if _pending(RunPhase.PROMOTE):
        ablation_result = run_ablation(panel, mode=mode, event_log=event_log,
                                       identity=identity)
        checkpoint.mark_completed(
            RunPhase.PROMOTE, progress=_progress(RunPhase.PROMOTE, ablation_result))
    else:
        print("[断点续跑] PROMOTE 已完成，跳过")
        ablation_result = None

    print("\n" + "=" * 60)
    print("完整流程结束")
    print("=" * 60)

    return {
        "kernel": kernel_result,
        "shadow": shadow_result,
        "ablation": ablation_result,
        "run_id": identity.run_id,
    }
