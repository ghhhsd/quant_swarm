"""多 agent 治理研究循环（链 B）生产入口。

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

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_ROOT, "src"))

from quant_panel import (  # noqa: E402
    DataChangedError, Provenance, ResearchMode, assert_mode_consistent,
)
from quant_ingest import (  # noqa: E402
    DataLayout, PanelBuilder, SyntheticDataConfig, SyntheticDataGenerator,
    load_fused_panel, FUSED_PANEL_BUILDER_VERSION, compute_filter_fingerprint,
)
from quant_swarm.core.event_log.bootstrap import create_event_log  # noqa: E402
from quant_swarm.core.runmode import RunMode, RuntimeMode  # noqa: E402
from quant_swarm.core.run_identity import RunIdentity  # noqa: E402
from quant_swarm.core.research_mode import enter_research_mode  # noqa: E402
from quant_swarm.core.effect import (  # noqa: E402
    READ_ONLY, RESUME, ReadOnlyEventLog, ReplayContexts,
)
from quant_swarm.core.llm import create_llm_client  # noqa: E402
from quant_swarm.main_tier.l2_agents.llm_client import StubLLMClient  # noqa: E402
from quant_swarm.orchestration.orchestrator import Orchestrator  # noqa: E402
from quant_swarm.orchestration.run_single_round import run_single_round  # noqa: E402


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
        builder_version=(args.builder_version or FUSED_PANEL_BUILDER_VERSION),
        drop_st=args.drop_st == "true",
        universe_label=args.universe,
        expected_filter_fingerprint=args.expected_filter_fingerprint,
        mode=mode,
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
        builder_version=(args.builder_version or FUSED_PANEL_BUILDER_VERSION
                         if not args.synthetic else "synthetic"),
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

    llm = build_llm(
        event_log, real=args.real, stub_seed=args.stub_seed,
        replay_context=(replay.llm_context if replay is not None else None),
    )
    from quant_swarm.main_tier.l7_agent_evolution.prompt_gate import PromptGate
    orch = Orchestrator(
        event_log=event_log, llm=llm, panel=panel,
        replay_contexts=replay,   # 内部把 trial/llm context 下传惰性组件
    )
    total_budget = args.total_budget

    for round_idx in range(1, args.rounds + 1):
        print(f"\n=== 研究轮次 {round_idx}/{args.rounds}（12 步 Saga）===")
        result = run_single_round(
            round_idx, orch,
            gate=None,  # Orchestrator 内部已惰性构造 prompt_gate 供 L7 消费
            event_log=event_log,
            total_budget=total_budget,
        )
        gov = result.get("gov")
        n = gov.get_trial_n(result.get("batch_id", "")) if gov else None
        print(f"轮次完成：N={n}，backtested={len(result.get('backtested', []))}，"
              f"promoted={len(result.get('promoted', []))}，"
              f"l7_finalized={len(result.get('l7_finalized', []))}")

    print("\n=== 链 B 研究循环结束 ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
