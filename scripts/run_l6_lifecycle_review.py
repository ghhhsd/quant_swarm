"""L6 因子池治理命令（Q111 P1）。

从组合根装配面板/事件库/lifecycle，从面板算真实 OOS 指标（oos_sharpe +
截面 rank IC），推进已晋升因子的生命周期状态。与挖掘 Saga 完全解耦——
触发频率交给外部调度器。

编排真相源在 `qagents.l6_skillstore.lifecycle_review.run_review`（纯依赖注入）；
本脚本只做运维装配（argparse + 组合根 + identity），故不需要 qops 反向依赖
qagents（生产包拓扑保持干净）。
"""
from __future__ import annotations

import argparse
import os
import sys
from typing import List, Optional

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_ROOT, "src"))

from qledger.event_log import create_event_log  # noqa: E402
from qpanel.research_mode import ResearchMode  # noqa: E402
from qagents.l6_skillstore.factor_lifecycle import FactorLifecycleManager  # noqa: E402
from qagents.l6_skillstore.lifecycle_review import run_review  # noqa: E402
from qdata import _PRODUCTION_SOURCE_ID  # noqa: E402
from qops.composition_root import _build_panel  # noqa: E402
from qops.run_identity import RunIdentity  # noqa: E402


def _parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        description="L6 因子池治理：从面板算真实 OOS 指标并推进因子状态")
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
    ap.add_argument("--event-log", default="l6_review_events.db")
    ap.add_argument("--run-id", default=None, help="显式钉 run_id；缺省自动生成")
    ap.add_argument("--train-window", type=int, default=500)
    ap.add_argument("--oos-window", type=int, default=252)
    ap.add_argument("--step", type=int, default=63)
    return ap.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = _parse_args(argv)
    panel, _prov, window, fingerprint = _build_panel(args)
    event_log = create_event_log(args.event_log)
    manager = FactorLifecycleManager(event_log)

    mode = (ResearchMode.EXPLORATORY if args.exploratory
            else ResearchMode.FORMAL)
    identity = RunIdentity.create(
        mode, note="l6_lifecycle_review",
        window_start=window[0] if window else "",
        window_end=window[1] if window else "",
        data_fingerprint=fingerprint,
        run_id=args.run_id,
    )
    result = run_review(
        manager=manager, event_log=event_log, panel=panel,
        panel_fingerprint=fingerprint, run_id=identity.run_id,
        train_window=args.train_window, oos_window=args.oos_window,
        step=args.step,
    )
    d = result.to_dict()
    print(
        f"[l6-review] run_id={result.run_id} "
        f"observations={len(d['source']['observations'])} "
        f"skipped_no_expression={len(d['source']['skipped_no_expression'])} "
        f"skipped_eval_error={len(d['source']['skipped_eval_error'])} "
        f"advanced={len(d['review']['advanced'])} "
        f"duplicates={len(d['review']['skipped_duplicate'])}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
