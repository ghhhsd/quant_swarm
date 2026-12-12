"""
全市场深度字段拉取（v6.25）：FTShare 免费通道，逐只并发 + 断点续拉。

解决的问题：
    fused_all / fused_full 虽已铺到 5,583 只，但 pe/pb/ps/市值/资金流
    仍只覆盖原 30 只。历史教训：100 只扩池因这些字段覆盖为 0，
    Sharpe 从 0.760 掉到 0.686。

通道选型（2026-12-04 实测）：
    FTShare 的 eastmoney 代理直接返回 pe_ttm / pb_mrq / ps_ttm /
    total_market_cap / main_net，与现有 30 只字段口径完全一致，
    无需从财报推导，也没有 PIT 前视风险。
    - valuation：2018-01-02 起（600000 实测 2,164 行）
    - flow：2024-01-02 起（600000 实测 707 行，与现有 703 日一致）
    - 北交所（82xxxx / 92xxxx）无数据，写空缓存跳过。

    不用同花顺：dump 无估值；capital-flow 明确不开放外部接入。
    不用 neodata：虽支持 10 只/批，但只能对话式调用，不适合大批量落盘。

设计：
    - 每线程独立 FTShareDataSource，避免共享 MCP session id。
    - 每只成功即写 raw/<kind>/<code>.parquet（临时文件 + 原子 rename）。
    - 空结果也写缓存，避免反复重试无数据标的。
    - 失败写 manifest.json，可用 --resume 跳过已完成。
    - 落盘用新 source_id，不覆盖原 30 只表（分区不可变，且避免改变
      既有 data_version_hash）。

用法：
    python scripts/fetch_ftshare_all.py --limit 20              # 冒烟
    python scripts/fetch_ftshare_all.py --resume                # 全量
    python scripts/fetch_ftshare_all.py --finalize              # 合并落 L1
    python scripts/fetch_ftshare_all.py --finalize --verify     # 覆盖率校验
"""
import argparse
import concurrent.futures
import json
import sys
import time
from pathlib import Path
from typing import List, Optional

import polars as pl

from quant_swarm.core.data import DataLayout, FTShareDataSource, IngestPipeline
from quant_swarm.core.event_log import SqliteEventLog

# kind -> (raw 子目录, L1 source_id, 起始日)
KIND_SPECS = {
    "valuation": ("ftshare_all_valuation", "ftshare_valuation_all", "20180101"),
    "flow": ("ftshare_all_flow", "ftshare_capital_flow_all", "20240101"),
}

BASE_SOURCE = "market_daily_full"
END_DATE = "20261203"


def load_codes(layout: DataLayout, limit: Optional[int] = None) -> List[str]:
    """从全历史价量基底取标的清单。"""
    # 不能用 Path.exists() 判断 glob 字符串（不展开通配符），直接交给 polars
    src = layout.source_parquet_dir(BASE_SOURCE) / "date=*" / "*.parquet"
    lf = pl.scan_parquet(str(src))
    codes = sorted(lf.select("asset").unique().collect()["asset"].to_list())
    return codes[:limit] if limit else codes


def fetch_one(kind: str, code: str, raw_dir: Path, start: str, end: str,
              interval: float, event_log, retries: int = 3) -> tuple:
    """拉取单只；成功/空均落缓存，返回 (code, status, rows)。"""
    cache = raw_dir / f"{code}.parquet"
    if cache.exists():
        return code, "cached", 0

    source = FTShareDataSource(request_interval=interval,
                              event_log=event_log)
    # 关键：FTShare 的 valuation 工具只认 6 位裸码；传 000001.SZ 会静默返回
    # 空 data（不报错），曾在全市场拉取中造成 5,583 个 0 行空壳文件。
    # flow 工具恰好兼容带后缀代码，但统一传裸码两边都安全。
    bare = code.split(".")[0]
    for attempt in range(retries):
        try:
            df = source.load_history([bare], kind=kind, start=start, end=end)
            tmp = cache.with_suffix(".tmp")
            df.write_parquet(tmp)
            tmp.rename(cache)
            return code, "ok" if df.height else "empty", df.height
        except Exception as exc:
            msg = str(exc)[:100]
            if attempt == retries - 1:
                return code, f"FAIL: {msg}", 0
            time.sleep(2 ** attempt)
    return code, "FAIL", 0


def fetch_phase(kind: str, codes: List[str], layout: DataLayout,
                interval: float, workers: int, event_log) -> int:
    raw_name, _, start = KIND_SPECS[kind]
    raw_dir = layout.raw_dir / raw_name
    raw_dir.mkdir(parents=True, exist_ok=True)

    todo = [c for c in codes if not (raw_dir / f"{c}.parquet").exists()]
    print(f"[{kind}] 待拉 {len(todo)} / {len(codes)}，缓存 {len(codes) - len(todo)}")
    if not todo:
        return 0

    failed = {}
    done = 0
    t0 = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(fetch_one, kind, c, raw_dir, start, END_DATE,
                        interval, event_log): c
            for c in todo
        }
        for fut in concurrent.futures.as_completed(futures):
            code, status, rows = fut.result()
            done += 1
            if status.startswith("FAIL"):
                failed[code] = status
            if done % 100 == 0 or done == len(todo):
                elapsed = time.time() - t0
                print(f"[{kind}] {done}/{len(todo)}  失败 {len(failed)}  "
                      f"用时 {elapsed / 60:.1f}min", flush=True)

    manifest = raw_dir / "manifest.json"
    manifest.write_text(json.dumps({
        "kind": kind, "start": start, "end": END_DATE,
        "requested": len(todo), "failed": failed,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[{kind}] 完成：失败 {len(failed)}，清单 {manifest}")
    return len(failed)


def finalize_phase(kind: str, layout: DataLayout, event_log,
                   verify: bool = False) -> int:
    raw_name, source_id, _ = KIND_SPECS[kind]
    raw_dir = layout.raw_dir / raw_name
    files = sorted(raw_dir.glob("*.parquet"))
    if not files:
        print(f"[{kind}] raw 缓存为空，无法落盘")
        return 1

    frames = [pl.read_parquet(f) for f in files]
    df = (
        pl.concat(frames, how="vertical")
        .sort(["date", "asset"])
        .unique(subset=["date", "asset"], keep="last")
    )
    n_assets = df["asset"].n_unique()
    print(f"[{kind}] 合并 {len(frames)} 只 -> {df.height} 行 / "
          f"{n_assets} 只 / {df['date'].n_unique()} 天")

    if verify:
        cover = df.group_by("date").agg(pl.col("asset").n_unique().alias("n")) \
                  .sort("date")
        print(f"[{kind}] 首日宽度 {cover['n'][0]}，末日宽度 {cover['n'][-1]}，"
              f"中位宽度 {cover['n'].median()}")

    pipeline = IngestPipeline(layout, event_log=event_log)
    result = pipeline.ingest_dataframe(
        df, source_id=source_id, batch_id=f"{source_id}_full",
    )
    print(f"[{kind}] 落盘完成：", result.to_dict())
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--kind", choices=list(KIND_SPECS) + ["all"], default="all")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--finalize", action="store_true")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--interval", type=float, default=0.05)
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args()

    layout = DataLayout().ensure_dirs()
    event_log = SqliteEventLog(
        str(layout.events_dir / "fetch_ftshare_all_events.db"))
    kinds = list(KIND_SPECS) if args.kind == "all" else [args.kind]

    if args.finalize:
        for kind in kinds:
            rc = finalize_phase(kind, layout, event_log, verify=args.verify)
            if rc != 0:
                return rc
        return 0

    codes = load_codes(layout, args.limit)
    print(f"标的清单 {len(codes)} 只，起始 {codes[:3]} ... {codes[-3:]}")
    for kind in kinds:
        rc = fetch_phase(kind, codes, layout, args.interval, args.workers,
                         event_log)
        if rc and not args.resume:
            print(f"[{kind}] 有失败项，可用 --resume 重试")
    return 0


if __name__ == "__main__":
    sys.exit(main())
