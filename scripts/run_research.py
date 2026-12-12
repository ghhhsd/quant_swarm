"""研究流程组合根：生产侧物化产物 → 研究侧钉版本打开 → 跑完整流程。

研究入口（run_min_kernel / run_shadow / run_ablation / run_full）只接受 Panel；
"用哪张表、什么口径、是否过滤"全部在这里（组合根）决定并固化进产物身份。

用法：
    # 从 L1 物化层构建产物并跑完整流程（默认基准源 fused）
    python scripts/run_research.py

    # 重放历史窗口：构建期钉日期，产物内容/版本与当时一致
    python scripts/run_research.py --start-date 2025-01-01 --end-date 2025-12-31

    # 复用已物化的产物（必须钉版本，没有 latest）
    python scripts/run_research.py --name panel_main --version v-xxxxxxxx

    # 合成数据（离线/确定性）
    python scripts/run_research.py --synthetic --n-days 400 --n-assets 20

    # 只看有哪些版本
    python scripts/run_research.py --name panel_main --list
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from quant_panel import Provenance, ResearchMode  # noqa: E402
from quant_ingest import (  # noqa: E402
    DataLayout, ParquetArtifactStore, build_panel_artifact,
    DEFAULT_BASE_SOURCE_ID, SyntheticDataGenerator, SyntheticDataConfig,
)
from quant_swarm.core.event_log.bootstrap import create_event_log  # noqa: E402
from quant_swarm.core.run_identity import RunIdentity  # noqa: E402
from quant_swarm.orchestration import (  # noqa: E402
    run_full, run_min_kernel, run_shadow,
)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", default="panel_main", help="产物名")
    ap.add_argument("--version", default=None, help="钉版本打开已物化产物")
    ap.add_argument("--source", default=DEFAULT_BASE_SOURCE_ID, help="L1 基准源")
    ap.add_argument("--aux", default="", help="辅助源，逗号分隔")
    ap.add_argument("--start-date", default=None,
                    help="构建期起始日期（重放历史窗口）；进入产物 caliber")
    ap.add_argument("--end-date", default=None,
                    help="构建期结束日期（重放历史窗口）；进入产物 caliber")
    ap.add_argument("--data-root", default=None, help="数据根目录（默认 DataLayout()）")
    ap.add_argument("--synthetic", action="store_true", help="用合成数据物化产物")
    ap.add_argument("--n-days", type=int, default=400)
    ap.add_argument("--n-assets", type=int, default=20)
    ap.add_argument("--exploratory", action="store_true",
                    help="探索态产物（研究入口会拒绝，不得计入 N）")
    ap.add_argument("--event-log", default="events.db")
    ap.add_argument("--list", action="store_true", help="只列出版本")
    args = ap.parse_args()

    event_log = create_event_log(args.event_log)
    layout = DataLayout(args.data_root) if args.data_root else DataLayout()
    store = ParquetArtifactStore(layout, event_log=event_log)

    if args.list:
        for v in store.list_versions(args.name):
            print(v)
        return

    if args.version:
        panel = store.open(args.name, args.version)
    elif args.synthetic:
        df = SyntheticDataGenerator(
            SyntheticDataConfig(n_days=args.n_days, n_assets=args.n_assets)
        ).generate()
        artifact = store.write(
            args.name, df,
            caliber={"source_id": "synthetic"},
            builder_version="synthetic-1",
            provenance=(Provenance.EXPLORATORY if args.exploratory
                        else Provenance.PUBLISHED),
        )
        panel = store.open(args.name, artifact.version)
    else:
        artifact = build_panel_artifact(
            store, name=args.name,
            base_source_id=args.source,
            aux_source_ids=[s for s in args.aux.split(",") if s],
            start_date=args.start_date,
            end_date=args.end_date,
            provenance=(Provenance.EXPLORATORY if args.exploratory
                        else Provenance.PUBLISHED),
        )
        panel = store.open(args.name, artifact.version)

    print(f"产物: {args.name}@{panel.artifact_id} "
          f"provenance={panel.provenance.value} shape={panel.shape()}")

    # 顶层 run 身份（Q40）：一次顶层运行创建一个 run_id，下传所有入口，
    # RESEARCH_MODE_ENTERED 只写一条；窗口/数据指纹进声明供重放核对。
    mode = (ResearchMode.EXPLORATORY
            if panel.provenance is Provenance.EXPLORATORY
            else ResearchMode.FORMAL)
    identity = RunIdentity.create(
        mode=mode,
        window_start=args.start_date or "",
        window_end=args.end_date or "",
        data_fingerprint=panel.artifact_id,
        # builder_version 当前未暴露到 panel，留空；A′ 切主链路时由组合根填。
    )
    print(f"run_id: {identity.run_id}")

    if mode is ResearchMode.EXPLORATORY:
        # 探索态产物：只能走 EXPLORATORY 研究模式（可跑、不计 N、不进基线/晋升），
        # 消融与完整流程产出可证伪基线与晋升决策，探索态硬拒。
        print("探索态产物：跑最小内核 + shadow（不计 N、不进基线/晋升）")
        run_min_kernel(panel, mode=mode, event_log=event_log,
                       identity=identity)
        run_shadow(panel, mode=mode, event_log=event_log, identity=identity)
    else:
        run_full(panel, mode=mode, event_log=event_log, identity=identity)


if __name__ == "__main__":
    main()
