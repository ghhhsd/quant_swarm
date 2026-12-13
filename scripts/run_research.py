"""研究流程组合根：fused 单表 → 薄适配 Panel → 跑完整流程（A′）。

A′ 切主链路（2026-12-13）：生产主线从 fused parquet 直接读 Panel，不再
物化 write-once 产物。数据身份由窗口内 fused 分区指纹承担（Q32），窗口
必填钉死（Q35）。探索态由运行参数 mode 声明（Q17/Q39），不再依赖产物打标。

用法：
    # 真实 fused 主链路（窗口必填，钉死历史）
    python scripts/run_research.py --start-date 2025-01-01 --end-date 2025-12-31

    # 重放：显式声明基线指纹 + builder 版本 + 过滤口径，不符则 DataChangedError
    python scripts/run_research.py --start-date 2025-01-01 --end-date 2025-12-31 \
        --version-hash <fingerprint> --builder-version fused-panel-1 \
        --drop-st true --universe '' --expected-filter-fingerprint <filter_fp>

    # 合成数据（离线/确定性，不写产物、不入 fused）
    python scripts/run_research.py --synthetic --n-days 400 --n-assets 20
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from quant_panel import (  # noqa: E402
    DataChangedError, Provenance, ResearchMode,
)
from quant_ingest import (  # noqa: E402
    DataLayout, PanelBuilder, SyntheticDataConfig, SyntheticDataGenerator,
    load_fused_panel, FUSED_PANEL_BUILDER_VERSION, compute_filter_fingerprint,
)
from quant_swarm.core.event_log.bootstrap import create_event_log  # noqa: E402
from quant_swarm.core.run_identity import RunIdentity  # noqa: E402
from quant_swarm.core.replay import (  # noqa: E402
    ExecutionJournal, DEFAULT_AUTO_CHECKPOINT_INTERVAL,
)
from quant_swarm.core.ops.run_lifecycle import (  # noqa: E402
    PRODUCTION_STAGES, RunCheckpoint, RunPhase, RunRecovery,
)
from quant_swarm.orchestration import (  # noqa: E402
    run_full, run_min_kernel, run_shadow,
)


def _build_synthetic_panel(args) -> tuple:
    """离线合成路径：内存直接构 Panel，不写产物、不走 fused 指纹。

    synthetic 是测试/离线降级路径，没有 fused 分区、无法算窗口指纹；其
    artifact_id 用确定性合成标记（不伪装成 fused 指纹），仍可跑研究入口
    的门控（provenance 非空即可）。生产主链路不走这里。
    """
    df = SyntheticDataGenerator(
        SyntheticDataConfig(n_days=args.n_days, n_assets=args.n_assets, seed=42)
    ).generate()
    panel = PanelBuilder().build(df)
    panel.artifact_id = "synthetic-local"
    panel.provenance = (Provenance.EXPLORATORY if args.exploratory
                        else Provenance.PUBLISHED)
    return panel, ("", ""), ""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start-date", default=None,
                    help="钉死历史起点（真实 fused 主链路必填，拒 None）")
    ap.add_argument("--end-date", default=None,
                    help="钉死历史终点（真实 fused 主链路必填，拒 None）")
    ap.add_argument("--version-hash", default=None,
                    help="重放基线指纹（Q32）；不符抛 DataChangedError")
    ap.add_argument("--builder-version", default=None,
                    help="重放基线构建器版本（Q27）；缺省用当前版本")
    ap.add_argument("--drop-st", choices=["true", "false"], default="true",
                    help="本次 ST 过滤口径（Q39）；重放须与基线一致")
    ap.add_argument("--universe", default="",
                    help="本次股票池标识（Q39），与 RunIdentity.universe 同源")
    ap.add_argument("--expected-filter-fingerprint", default=None,
                    help="重放基线过滤口径指纹（Q39）；不符抛 DataChangedError")
    ap.add_argument("--data-root", default=None, help="数据根目录（默认 DataLayout()）")
    ap.add_argument("--synthetic", action="store_true", help="用合成数据离线跑（不写盘）")
    ap.add_argument("--n-days", type=int, default=400)
    ap.add_argument("--n-assets", type=int, default=20)
    ap.add_argument("--exploratory", action="store_true",
                    help="探索态运行（不计 N、不进基线/晋升）")
    ap.add_argument("--event-log", default="events.db")
    ap.add_argument("--resume-run-id", default=None,
                    help="从断点续跑（Q49）：复用同一 run_id，跳过已完成阶段，"
                         "不重放；须与上次同窗口/数据指纹/过滤口径")
    ap.add_argument("--auto-checkpoint-interval", type=int,
                    default=DEFAULT_AUTO_CHECKPOINT_INTERVAL,
                    help="effect 事件每跨过该条数阈值自动落检查点（Q63，"
                         "加速只读重建；检查点损坏自动退化全量 fold）")
    args = ap.parse_args()

    event_log = create_event_log(args.event_log)
    mode = (ResearchMode.EXPLORATORY if args.exploratory
            else ResearchMode.FORMAL)
    # Q39：过滤口径由本次运行参数声明，与其指纹一并进顶层身份；重放时
    # --expected-filter-fingerprint 用上一次打印的 filter_fingerprint 钉死。
    drop_st = args.drop_st == "true"
    universe = args.universe
    filter_fp = compute_filter_fingerprint(drop_st, universe)

    if args.synthetic:
        panel, window, fingerprint = _build_synthetic_panel(args)
        builder = FUSED_PANEL_BUILDER_VERSION
    else:
        # Q35 选 a：真实主链路窗口必填、拒 None。
        if not args.start_date or not args.end_date:
            ap.error("真实 fused 主链路必须显式传 --start-date 与 --end-date"
                     "（钉死历史窗口；无窗口会使指纹随每日新增误报）")
        root = args.data_root or DataLayout().root
        try:
            panel = load_fused_panel(
                root,
                start_date=args.start_date, end_date=args.end_date,
                version_hash=args.version_hash,
                builder_version=(args.builder_version
                                 or FUSED_PANEL_BUILDER_VERSION),
                drop_st=drop_st,
                universe_label=universe,
                expected_filter_fingerprint=args.expected_filter_fingerprint,
                mode=mode,
            )
        except DataChangedError as exc:
            print(f"数据口径已变更，重放中止：{exc}")
            raise
        window = (args.start_date, args.end_date)
        fingerprint = panel.artifact_id
        builder = args.builder_version or FUSED_PANEL_BUILDER_VERSION

    print(f"数据面板: shape={panel.shape()} artifact_id={fingerprint[:16]} "
          f"provenance={panel.provenance.value} window={window}")
    print(f"过滤口径: drop_st={drop_st} universe={universe!r} "
          f"filter_fingerprint={filter_fp}"
          "（重放传 --expected-filter-fingerprint 钉死）")

    # 顶层 run 身份（Q40）：一次顶层运行一个 run_id，下传所有入口；
    # data_fingerprint 由 fused 指纹填充（Q36 统一），窗口/构建器版本进声明，
    # RESEARCH_MODE_ENTERED 只写一条；重放端从声明自动读 W 重算（Q35）。
    identity = RunIdentity.create(
        mode=mode,
        window_start=window[0], window_end=window[1],
        data_fingerprint=fingerprint,
        builder_version=builder,
        drop_st=drop_st,
        universe=universe,
        # 续跑复用原 run_id（Q49）：事件流按 scope 重建进度，不新建 run 身份
        run_id=args.resume_run_id,
    )
    print(f"run_id: {identity.run_id}")

    # Q63：effect 级执行日志 + 自动检查点。检查点只存 ExecutionState 投影
    # （可丢弃的加速结构），事实源仍是 append-only 事件流；阈值未到不落盘。
    journal = ExecutionJournal.attach(
        event_log, identity,
        auto_checkpoint_interval=args.auto_checkpoint_interval)

    if mode is ResearchMode.EXPLORATORY:
        print("探索态运行：最小内核 + shadow（不计 N、不进基线/晋升）")
        # 探索态是随手试，不建 run 级恢复点（不计 N、不晋升，无续跑价值）
        run_min_kernel(panel, mode=mode, event_log=event_log,
                       identity=identity)
        run_shadow(panel, mode=mode, event_log=event_log, identity=identity)
    else:
        # run 级恢复点（Q49）：组合根负责 COLD_START（面板就绪）/ INGEST
        # （声明就绪），run_full 负责 MINE/GRADE/PROMOTE。续跑时从事件流
        # 重建进度，用 RunCheckpoint.resume 从断点起，不重放已完成阶段。
        if args.resume_run_id:
            recovered = RunRecovery(
                event_log, stages=PRODUCTION_STAGES).recover(identity.run_id)
            cp = RunCheckpoint.resume(event_log, recovered,
                                      stages=PRODUCTION_STAGES)
            print(f"从断点续跑：已完成 "
                  f"{sorted(p.value for p in recovered.completed_phases)}，"
                  f"下一步 "
                  f"{cp.current_phase.value if cp.current_phase else '无'}")
        else:
            cp = RunCheckpoint(event_log, identity.run_id,
                               stages=PRODUCTION_STAGES)
            cp.start()
            cp.mark_completed(RunPhase.COLD_START)
            cp.mark_completed(RunPhase.INGEST)
        run_full(panel, mode=mode, event_log=event_log, identity=identity,
                 checkpoint=cp, journal=journal)


if __name__ == "__main__":
    main()
