"""L7 独立反思命令（Q106 / Q111 P2）。

按条数门槛（距上次 reflect 新增 skill_graded >= N）触发一次季度反思，
与挖掘 Saga 完全解耦——无 wall-clock、不看 round_idx。触发频率交给外部
调度器（显式命令 / 每日任务）。

门槛与锚点真相源在 `qagents.l7_agent_evolution.reflect_gate`（纯函数）；
reflect 本体沿用 `QuarterlyReflector.reflect`，不修改其 Saga 调用路径。
"""
from __future__ import annotations

import argparse
import os
import sys
from typing import List, Optional

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_ROOT, "src"))

from qledger import events as flow_events  # noqa: E402
from qledger.event_log import create_event_log  # noqa: E402
from qagents.l7_agent_evolution.reflect_gate import (  # noqa: E402
    reflect_gate_decision,
    record_reflect_completed,
)
from qops.composition_root import _load_env, build_llm  # noqa: E402


def _parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        description="L7 独立反思：按新增评分条数门槛触发季度反思")
    ap.add_argument("--event-log", default="agent_cycle_events.jsonl")
    ap.add_argument("--threshold", type=int, default=90,
                    help="距上次反思新增 skill_graded 条数门槛")
    ap.add_argument("--run-id", default="", help="锚点事件 run_id")
    ap.add_argument("--real", action="store_true", help="真机 LLM（默认 STUB）")
    ap.add_argument("--stub-seed", type=int, default=1)
    ap.add_argument("--dry-run", action="store_true",
                    help="只判门槛，不执行 reflect、不写锚点")
    return ap.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = _parse_args(argv)
    log = create_event_log(args.event_log)
    grades = log.query(flow_events.SKILL_GRADED)
    anchors = log.query(flow_events.L7_REFLECT_COMPLETED)
    decision = reflect_gate_decision(
        skill_graded_events=grades, reflect_events=anchors,
        threshold=args.threshold,
    )
    print(f"[l7-reflect] {decision.reason} "
          f"(now={decision.n_grades_now} seen={decision.n_grades_seen} "
          f"new={decision.n_new} threshold={decision.threshold})")
    if not decision.should_reflect:
        return 0
    if args.dry_run:
        print("[l7-reflect] dry-run：门槛已达成，跳过执行")
        return 0

    # 与主链 run_agent_cycle 同一套 .env 加载：否则 --real 下 provider 回落到
    # 无密钥的 openai，调用失败被 best-effort 吞掉、proposals 恒为 0。
    _load_env(os.path.join(_ROOT, ".env"))

    # 门槛达成 → 装配最小依赖执行 reflect。tracker 只需读 learnings 审计，
    # 用空 registry（reflect 的 step6 只查 get_all_learnings）。
    try:
        from qagents.l7_agent_evolution.quarterly_reflector import QuarterlyReflector
        from qagents.l7_agent_evolution.skill_state_tracker import SkillStateTracker
        from qagents.skill.registry import SkillRegistry

        registry = SkillRegistry(event_log=log)
        tracker = SkillStateTracker(log, registry)
        tracker.rebuild()
        llm = build_llm(log, real=args.real, stub_seed=args.stub_seed)
        reflector = QuarterlyReflector(log, tracker, llm)
        # reflect 内部仍按 grades[-90:] 取事实（与门槛解耦，事实窗口固定）
        result = reflector.reflect(round_idx=0)
    except Exception as exc:  # noqa: BLE001 - best-effort，与 Saga L7 同纪律
        print(f"[l7-reflect] reflect 失败（不写锚点，下轮重试）: {exc}")
        return 1

    record_reflect_completed(
        log, n_grades_seen=decision.n_grades_now, run_id=args.run_id,
        n_proposals=len(result.proposals),
    )
    print(f"[l7-reflect] 完成：proposals={len(result.proposals)}，锚点已写")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
