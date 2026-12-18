"""多 agent 治理研究循环（链 B）生产装配真相源（Q91 组合根收编）。

旧入口 `scripts/run_agent_cycle.py` 现为薄 shim，仅保留 sys.path 引导与 CLI
委托；装配逻辑、双态门控与 Effect 恢复接线全部在本模块，`python -m
qops.composition_root` 与脚本入口等价。

与旧的 `scripts/run_research.py`（链 A：模板桩内核 + shadow + 消融）不同，
本入口装配真实 `Orchestrator.run_research_cycle()` 的 12 步 Saga：
L0 freeze → L1 narrator/proxy → L2 agent coding（真调 agent 网络 + LLM）
→ L4 sandbox/backtest → L5 referees/VAG/ablation → L6 shadow/promotion
→ L7 evolution tick。这才是「挖掘因子/回测/晋升生命周期治理/自进化」主链。

LLM 双态（v2 显式门控，禁止静默混用桩/真机）：
- 默认 STUB：显式 `RunMode.STUB` + `StubLLMClient`，真跑 12 步编排、真调
  agent 网络/门控/N 计数（不是链 A 那种模板桩），但不发 HTTP；按纪律
  STUB 世界产物不计 N / 不 promotion。
- `--real`：显式 `RunMode.REAL`，需真实 provider 密钥就绪，否则工厂直接
  抛 ModeViolationError（禁止降级为桩）。

数据侧沿用生产组合根口径：真实 fused 单表（窗口必填钉死）/ synthetic 离线。

用法：
    # STUB 跑通全链路（无密钥）
    python scripts/run_agent_cycle.py --synthetic --rounds 1
    # 真实 fused + STUB 后端
    python scripts/run_agent_cycle.py --start-date 2025-01-01 --end-date 2025-12-31
    # 真机（需密钥）
    python scripts/run_agent_cycle.py --synthetic --real
"""
from __future__ import annotations

import argparse
import os
import sys
from dataclasses import asdict
from pathlib import Path

# 从 src/qops/composition_root.py 回到项目根；.env 与旧脚本入口同一路径。
_ROOT = str(Path(__file__).resolve().parents[2])
sys.path.insert(0, os.path.join(_ROOT, "src"))

from qpanel import (  # noqa: E402
    DataChangedError, Provenance, ResearchMode, assert_mode_consistent,
    is_some, unwrap,
)
from qdata import (  # noqa: E402
    DataLayout, PanelBuilder, SyntheticDataConfig, SyntheticDataGenerator,
    load_fused_panel, FUSED_PANEL_BUILDER_VERSION,
    FUSED_ALL_PANEL_BUILDER_VERSION, _PRODUCTION_SOURCE_ID,
    compute_filter_fingerprint,
)
from qledger import ExperimentAnchor, compute_hash  # noqa: E402
from qledger.effect import (  # noqa: E402
    READ_ONLY, RESUME, ReadOnlyEventLog, ReplayContexts,
)
from qledger.event_log import create_event_log  # noqa: E402
from qops.ops import RunContext, close_context  # noqa: E402
from qops.ops.cost_benefit_feedback import CostBenefitFeedback  # noqa: E402
from qops.ops.run_lifecycle import (  # noqa: E402
    FULL_RUN_STAGES, RunCheckpoint, RunPhase,
)
from qops.research_mode import enter_research_mode  # noqa: E402
from qops.run_identity import RunIdentity  # noqa: E402
from qops.runmode import RunMode, RuntimeMode  # noqa: E402
from qagents import StubLLMClient  # noqa: E402
from qorchestrator import run_single_round  # noqa: E402
from qorchestrator.orchestrator import Orchestrator  # noqa: E402
from qcommon.version import __version__  # noqa: E402
from qledger.config import GLOBAL_THRESHOLDS  # noqa: E402
from qllm import create_llm_client  # noqa: E402


def _load_env(path: str) -> None:
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v


def _source_id(args) -> str:
    """本次真实数据源：生产默认 fused_all 全量，可用 --source-id 覆盖。"""
    return str(getattr(args, "source_id", None) or _PRODUCTION_SOURCE_ID).strip()


def _builder_version(args) -> str:
    """构建器版本随源切换：fused_all 与 fused 各有独立版本号。"""
    if getattr(args, "builder_version", None):
        return str(args.builder_version).strip()
    return (FUSED_ALL_PANEL_BUILDER_VERSION
            if _source_id(args) == "fused_all"
            else FUSED_PANEL_BUILDER_VERSION)


def _build_panel(args) -> tuple:
    """返回 (panel, provenance, window, fingerprint)。"""
    if args.synthetic:
        df = SyntheticDataGenerator(
            SyntheticDataConfig(n_days=args.n_days, n_assets=args.n_assets, seed=7)
        ).generate()
        panel = PanelBuilder().build(df)
        panel.artifact_id = "synthetic-local"
        panel.provenance = (Provenance.EXPLORATORY if args.exploratory
                            else Provenance.PUBLISHED)
        return panel, panel.provenance, ("synthetic", "synthetic"), "synthetic-local"

    if not args.start_date or not args.end_date:
        raise SystemExit("真实 fused 主链路必须显式传 --start-date 与 --end-date")
    root = args.data_root or DataLayout().root
    mode = (ResearchMode.EXPLORATORY if args.exploratory else ResearchMode.FORMAL)
    panel = load_fused_panel(
        root, start_date=args.start_date, end_date=args.end_date,
        version_hash=args.version_hash,
        builder_version=_builder_version(args),
        drop_st=args.drop_st == "true",
        universe_label=args.universe,
        expected_filter_fingerprint=args.expected_filter_fingerprint,
        mode=mode,
        source_id=_source_id(args),
    )
    return panel, panel.provenance, (args.start_date, args.end_date), panel.artifact_id


def build_llm(event_log, *, real: bool, stub_seed: int = 1,
              replay_context=None):
    """按显式双态构造 LLM 客户端。

    ``replay_context``（Q84）：恢复入口传入时自动装配 A 类 LLM Effect 读回；
    默认 None 与 Q80 之前完全一致。快照存储由客户端自己构造（即使这里显式
    传 None，AuditedLLMClient 也会 new 一个默认 SnapshotStore），保证首跑
    落 resp_ref 供下次读回。
    """
    if real:
        runtime = RuntimeMode(mode=RunMode.REAL, require_real_deps=True,
                              note="agent-cycle-real")
        # 就绪检查交给 create_llm_client 的 mode 门控；未就绪直接抛，不降级
        return create_llm_client(
            event_log=event_log, mode=runtime,
            replay_context=replay_context)
    runtime = RuntimeMode(mode=RunMode.STUB, note="agent-cycle-stub")
    stub = StubLLMClient("stub", seed=stub_seed)
    return create_llm_client(
        event_log=event_log, mode=runtime,
        stub_backend=stub, snapshot_store=None,
        replay_context=replay_context,
    )


def build_experiment_anchor(*, data_fingerprint: str, llm_kind: str,
                            stub_seed: int, llm) -> ExperimentAnchor:
    """组合根构造实验锚点（v2 §2.3 六字段 + seed，全部来自真实装配）。

    provider/model 在 REAL 世界取服务端实际配置，STUB 世界显式标 STUB——
    不用默认值静默填出同一锚点；prompt/阈值哈希取自冻结参数，代码版本取
    包版本真相源。锚点经契约白名单进 ctx，由 NightlyGrader 写 scores。
    """
    from qagents.l7_agent_evolution.frozen_params import GRADING_PARAMS

    if llm_kind == "REAL":
        providers = getattr(llm, "providers", {}) or {}
        provider = ",".join(sorted(str(k) for k in providers)) or "unknown"
        models = sorted({
            str(getattr(v, "model", v)) for v in providers.values()
        })
        model = ",".join(models) or "unknown"
    else:
        provider = "STUB"
        model = "stub"
    return ExperimentAnchor(
        data_version=data_fingerprint,
        code_version=__version__,
        provider=provider,
        model=model,
        prompt_hash=compute_hash({"grading": asdict(GRADING_PARAMS)}),
        threshold_version=compute_hash(asdict(GLOBAL_THRESHOLDS)),
        seed=stub_seed,
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--synthetic", action="store_true", help="合成数据离线跑")
    ap.add_argument("--n-days", type=int, default=120)
    ap.add_argument("--n-assets", type=int, default=10)
    ap.add_argument("--start-date", default=None)
    ap.add_argument("--end-date", default=None)
    ap.add_argument("--version-hash", default=None)
    ap.add_argument("--builder-version", default=None)
    ap.add_argument("--drop-st", choices=["true", "false"], default="true")
    ap.add_argument("--universe", default="")
    ap.add_argument("--expected-filter-fingerprint", default=None)
    ap.add_argument("--data-root", default=None)
    ap.add_argument("--source-id", default=_PRODUCTION_SOURCE_ID,
                    help="真实 parquet 源标识：fused_all 全量（默认）/ fused 30 只")
    ap.add_argument("--exploratory", action="store_true")
    ap.add_argument("--real", action="store_true", help="真机后端（需密钥；默认 STUB）")
    ap.add_argument("--rounds", type=int, default=1, help="跑几轮研究循环")
    ap.add_argument("--total-budget", type=int, default=2)
    ap.add_argument("--event-log", default="agent_cycle_events.jsonl")
    ap.add_argument("--stub-seed", type=int, default=1)
    # Q84 恢复入口：显式声明 replay 模式（默认 off = 零行为变更）。
    # --resume-run-id 复用原 run_id（不新建身份）；不传则由 RunIdentity 生成。
    ap.add_argument("--replay-mode", choices=["off", RESUME, READ_ONLY],
                    default="off", help="Effect 读回模式；off=不注入（默认）")
    ap.add_argument("--resume-run-id", default=None,
                    help="恢复时复用原 run_id；须≥0 真实存在的历史 run")
    args = ap.parse_args()
    _load_env(os.path.join(_ROOT, ".env"))

    event_log = create_event_log(args.event_log)
    filter_fp = compute_filter_fingerprint(args.drop_st == "true", args.universe)
    try:
        panel, provenance, window, fingerprint = _build_panel(args)
    except DataChangedError as exc:
        print(f"数据口径已变更，研究循环中止：{exc}")
        raise

    print(f"面板 shape={panel.shape()} artifact_id={fingerprint[:16]} "
          f"provenance={provenance.value} window={window}")
    print(f"过滤口径 drop_st={args.drop_st} universe={args.universe!r} "
          f"filter_fingerprint={filter_fp}")
    llm_kind = "REAL" if args.real else "STUB"
    print(f"LLM 模式：{llm_kind}（显式双态；STUB 产物不计 N / 不晋升）")

    # 顶层研究身份（Q40）：一次顶层 run 一条 RESEARCH_MODE_ENTERED，
    # 窗口/数据指纹/构建器版本/过滤口径统一进声明（Q32/Q35/Q39）。
    # 链 A 删除后，这套声明责任由本入口承接，不再依赖 run_min_kernel。
    mode = (ResearchMode.EXPLORATORY if args.exploratory else ResearchMode.FORMAL)
    # 数据层门控（Q17/Q39）：FORMAL 拒探索态产物 / 匿名面板硬拒 / mode 必枚举。
    # 链 A 删除后由本入口承接，不因换链丢失纪律。
    assert_mode_consistent(mode, panel)
    # Q84：READ_ONLY 是只读重建语义，必须有源 run 可读；无源则显式拒绝，
    # 不静默新建 run（否则 fold 空 state → 处处未命中 → 抛停，无意义）。
    if args.replay_mode == READ_ONLY and not args.resume_run_id:
        raise SystemExit(
            "READ_ONLY 模式必须显式传 --resume-run-id（无可重建的源 run）")
    identity = RunIdentity.create(
        mode=mode,
        note="agent-cycle",
        window_start=window[0], window_end=window[1],
        data_fingerprint=fingerprint,
        builder_version=("synthetic" if args.synthetic
                         else _builder_version(args)),
        drop_st=args.drop_st == "true",
        universe=args.universe,
        run_id=args.resume_run_id,   # 恢复复用原 id；None = 新建（首跑）
    )
    enter_research_mode(mode, panel, event_log, "run_agent_cycle",
                        identity=identity)
    print(f"run_id: {identity.run_id}  research_mode={mode.value} "
          f"window={window} fingerprint={fingerprint[:16]}")

    # Q84 恢复自动注入：mode != off 时从事件流一次 fold 出 ExecutionState，
    # 装配三处共享同源的 replay_context；三处组件由下面各自的构造入口取用。
    # mode=off（默认）完全跳过，链 B 真跑行为与 Q83 之前一致。
    replay = None
    if args.replay_mode != "off":
        replay = ReplayContexts.from_event_log(
            event_log, identity.run_id, mode=args.replay_mode)
        summary = replay.to_dict()
        print(f"Effect 恢复装配：mode={summary['mode']} "
              f"已落 effect={summary['effect_count']} "
              f"kinds={summary['kinds']} cursor={summary['cursor']!r}")
        # Q87：READ_ONLY 在组合根装一次写屏障——组件级事件（agent_trace /
        # narrative_* / skill_graded 等）此前不受四类 Effect context 管辖，
        # 逐点补抑制必漏；屏障让 append 只返回 detached Event，零写库。
        if args.replay_mode == READ_ONLY:
            event_log = ReadOnlyEventLog(event_log)

    # Q59 接线：运维门面从脚本装配收进包内——RunContext 是一次运行的
    # 成本/trace/模式边界，RunCheckpoint 记录 run 级阶段恢复点，
    # CostBenefitFeedback 把成本与有效因子产出关联动并写决策事件。
    # 必须在 READ_ONLY 写屏障**之后**装配：门面持有的就是被包裹的 log，
    # 否则 close/evaluate 会绕过屏障追加事件（Q87 零 append 回归）。
    runtime_mode = RuntimeMode(
        mode=(RunMode.REAL if args.real else RunMode.STUB),
        note="agent-cycle-ops",
    )
    run_context = RunContext(runtime_mode, event_log, run_id=identity.run_id)
    feedback = CostBenefitFeedback(event_log)

    llm = build_llm(
        event_log, real=args.real, stub_seed=args.stub_seed,
        replay_context=(replay.llm_context if replay is not None else None),
    )
    # Q59 接线：实验锚点在组合根一次构造，经 ResearchContext 白名单进 ctx，
    # L7 评分写口只认它派生的 experiment_id；组合根之外的直接调用仍可不传。
    anchor = build_experiment_anchor(
        data_fingerprint=fingerprint, llm_kind=llm_kind,
        stub_seed=args.stub_seed, llm=llm,
    )
    from qagents.l7_agent_evolution.prompt_gate import PromptGate
    orch = Orchestrator(
        event_log=event_log, llm=llm, panel=panel,
        replay_contexts=replay,   # 内部把 trial/llm context 下传惰性组件
        runtime_mode=runtime_mode,  # Q127：STUB 世界硬守卫（不计 N / 不晋升）
    )
    total_budget = args.total_budget

    for round_idx in range(1, args.rounds + 1):
        print(f"\n=== 研究轮次 {round_idx}/{args.rounds}（12 步 Saga）===")
        # 每轮一次 run 级阶段序列（MINE→GRADE→PROMOTE，REFLECT 不混入）。
        checkpoint = RunCheckpoint(
            event_log, identity.run_id, stages=FULL_RUN_STAGES)
        checkpoint.start()
        result = run_single_round(
            round_idx, orch,
            gate=None,  # Orchestrator 内部已惰性构造 prompt_gate 供 L7 消费
            event_log=event_log,
            total_budget=total_budget,
            experiment_anchor=anchor,
            run_context=run_context,
        )
        gov = result.get("gov")
        n = gov.get_trial_n(result.get("batch_id", "")) if gov else None
        promoted_count = len(result.get("promoted", []))
        print(f"轮次完成：N={n}，backtested={len(result.get('backtested', []))}，"
              f"promoted={promoted_count}，"
              f"l7_finalized={len(result.get('l7_finalized', []))}")
        checkpoint.mark_completed(RunPhase.MINE, progress={"n": n})
        checkpoint.mark_completed(
            RunPhase.GRADE,
            progress={"n_graded": result.get("n_graded", 0)},
        )
        checkpoint.mark_completed(
            RunPhase.PROMOTE, progress={"n": promoted_count})
        checkpoint.close()
        cost = run_context.cost()
        if is_some(cost):
            # STUB 世界 cost() 是 Unavailable，不记真机成本（降级产物不计 N）。
            feedback.record_cost("agent-cycle", unwrap(cost))
        feedback.record_yield("agent-cycle", promoted_count)
        feedback.evaluate("agent-cycle")

    summary = close_context(run_context)
    print(f"运行收口：mode={summary.mode} run_id={summary.run_id} "
          f"cost_state={summary.total_cost_cny.__class__.__name__}")
    print("\n=== 链 B 研究循环结束 ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
