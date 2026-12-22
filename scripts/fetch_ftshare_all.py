"""
全市场深度字段拉取（v6.26 / 路线 B，日更版）：FTShare 免费通道，逐只并发 + 断点续拉。

解决的问题：
    fused_all / fused_full 虽已铺到 5,583 只，但 pe/pb/ps/市值/资金流
    曾只覆盖原 30 只。历史教训：100 只扩池因这些字段覆盖为 0，
    Sharpe 从 0.760 掉到 0.686。

通道选型（2026-12-04 实测）：
    FTShare 的 eastmoney 代理直接返回 pe_ttm / pb_mrq / ps_ttm /
    total_market_cap / main_net，与现有契约字段口径完全一致，
    无需从财报推导，也没有 PIT 前视风险。
    - valuation：2018-01-02 起（600000 实测 2,164 行）
    - flow：2024-01-02 起（600000 实测 707 行）
    - 北交所（82xxxx / 92xxxx）无数据，写空缓存跳过。

路线 B 日更能力（2026-12-22 用户拍板）：
    - 解除旧版写死 END_DATE="20261203"；--end 默认当天（YYYYMMDD）。
    - --incremental：对已有缓存只拉「缓存最大日期+1 ~ --end」并合并回缓存，
      不再每次全历史重拉；新标的仍按 KIND_SPECS 起始日拉全历史。
    - --finalize 统一走 append_partitioned，只写 L1 尚不存在的日期分区，
      旧分区不动（分区不可变 + 幂等）；新分区写入前做覆盖率断言，
      残缺分区拒写，避免占位行阻塞后续回填。
    - 不用同花顺：dump 无估值；capital-flow 明确不开放外部接入。
    - 不用 neodata：虽支持 10 只/批，但只能对话式调用，不适合大批量落盘。

设计：
    - 每线程独立 FTShareDataSource，避免共享 MCP session id。
    - 每只成功即写 raw/<kind>/<code>.parquet（临时文件 + 原子 rename）。
    - 空结果也写缓存，避免反复重试无数据标的。
    - 失败写 manifest.json，可用 --resume 跳过已完成。
    - 落盘用新 source_id，不覆盖原 30 只表（分区不可变，且避免改变
      既有 data_version_hash）。

用法：
    python scripts/fetch_ftshare_all.py --limit 20                    # 冒烟
    python scripts/fetch_ftshare_all.py --resume                      # 全量续拉
    python scripts/fetch_ftshare_all.py --incremental --finalize --verify
"""
from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import json
import os
import sys
import time
from pathlib import Path
from typing import List, Optional

import polars as pl

_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from qdata import DataLayout, FTShareDataSource  # noqa: E402
from qdata.parquet_source import ParquetDataSource  # noqa: E402
from qledger.event_log import SqliteEventLog  # noqa: E402

# kind -> (raw 子目录, L1 source_id, 起始日)
KIND_SPECS = {
    "valuation": ("ftshare_all_valuation", "ftshare_valuation_all", "20180101"),
    "flow": ("ftshare_all_flow", "ftshare_capital_flow_all", "20240101"),
}

BASE_SOURCE = "market_daily"  # 全量当前标的池（market_daily_full 停 12-03，仅作回退）
# 新分区最低覆盖率（相对当日全市场标的数）；低于该值判定为源侧残缺，拒写。
DEFAULT_MIN_COVERAGE = 0.80


def today_yyyymmdd() -> str:
    return dt.date.today().strftime("%Y%m%d")


def load_codes(layout: DataLayout, limit: Optional[int] = None) -> List[str]:
    """从当前全市场价量底座取标的清单（market_daily 优先，缺失回退 full）。"""
    # 不能用 Path.exists() 判断 glob 字符串（不展开通配符），直接交给 polars
    src = layout.source_parquet_dir(BASE_SOURCE) / "date=*" / "*.parquet"
    if not list(layout.source_parquet_dir(BASE_SOURCE).glob("date=*")):
        src = layout.source_parquet_dir("market_daily_full") / "date=*" / "*.parquet"
    lf = pl.scan_parquet(str(src))
    codes = sorted(lf.select("asset").unique().collect()["asset"].to_list())
    return codes[:limit] if limit else codes


def _cache_max_date(cache: Path) -> Optional[dt.date]:
    if not cache.exists():
        return None
    df = pl.read_parquet(cache, columns=["date"])
    if df.is_empty():
        return None
    v = df["date"].max()
    return v if isinstance(v, dt.date) else dt.date.fromisoformat(str(v)[:10])


def fetch_one(kind: str, code: str, raw_dir: Path, start: str, end: str,
              interval: float, event_log, retries: int = 3,
              incremental: bool = False) -> tuple:
    """拉取单只；成功/空均落缓存，返回 (code, status, rows)。"""
    cache = raw_dir / f"{code}.parquet"
    fetch_start = start
    if incremental:
        max_date = _cache_max_date(cache)
        if max_date is not None:
            next_day = max_date + dt.timedelta(days=1)
            if next_day.strftime("%Y%m%d") > end:
                return code, "cached", 0
            fetch_start = next_day.strftime("%Y%m%d")
    elif cache.exists():
        return code, "cached", 0

    source = FTShareDataSource(request_interval=interval,
                              event_log=event_log)
    # 关键：FTShare 的 valuation 工具只认 6 位裸码；传 000001.SZ 会静默返回
    # 空 data（不报错），曾在全市场拉取中造成 5,583 个 0 行空壳文件。
    # flow 工具恰好兼容带后缀代码，但统一传裸码两边都安全。
    bare = code.split(".")[0]
    for attempt in range(retries):
        try:
            df = source.load_history([bare], kind=kind,
                                     start=fetch_start, end=end)
            if incremental and cache.exists():
                old = pl.read_parquet(cache)
                df = (
                    pl.concat([old, df], how="vertical_relaxed")
                    .sort(["date", "asset"])
                    .unique(subset=["date", "asset"], keep="last")
                )
            tmp = cache.with_suffix(f".{os.getpid()}.{id(code)}.tmp")
            df.write_parquet(tmp)
            # os.replace 在 Windows 上可原子覆盖已存在的缓存文件；
            # Path.rename 目标存在会抛 WinError 183（增量续拉必踩）。
            os.replace(tmp, cache)
            tag = "ok_inc" if incremental else ("ok" if df.height else "empty")
            return code, tag, df.height
        except Exception as exc:
            msg = str(exc)[:100]
            if attempt == retries - 1:
                return code, f"FAIL: {msg}", 0
            time.sleep(2 ** attempt)
    return code, "FAIL", 0


def fetch_phase(kind: str, codes: List[str], layout: DataLayout,
                interval: float, workers: int, event_log, *,
                start: Optional[str] = None, end: str = "",
                incremental: bool = False) -> int:
    raw_name, _, default_start = KIND_SPECS[kind]
    start = start or default_start
    end = end or today_yyyymmdd()
    raw_dir = layout.raw_dir / raw_name
    raw_dir.mkdir(parents=True, exist_ok=True)

    if incremental:
        todo = codes
        cached = 0
    else:
        todo = [c for c in codes if not (raw_dir / f"{c}.parquet").exists()]
        cached = len(codes) - len(todo)
    print(f"[{kind}] 待处理 {len(todo)} / {len(codes)}，已缓存 {cached}，"
          f"区间 {start}~{end}，增量={incremental}")
    if not todo:
        return 0

    failed = {}
    done = 0
    t0 = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(fetch_one, kind, c, raw_dir, start, end,
                        interval, event_log, 3, incremental): c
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
        "kind": kind, "start": start, "end": end,
        "incremental": incremental,
        "requested": len(todo), "failed": failed,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[{kind}] 完成：失败 {len(failed)}，清单 {manifest}")
    return len(failed)


def existing_partition_dates(out_dir: Path) -> set[dt.date]:
    dates: set[dt.date] = set()
    for p in out_dir.glob("date=*"):
        name = p.name.split("=", 1)[1]
        try:
            dates.add(dt.date.fromisoformat(name))
        except ValueError:
            continue
    return dates


def assert_new_partition_coverage(df: pl.DataFrame, out_dir: Path,
                                  expected_assets: int,
                                  min_coverage: float) -> list[dt.date]:
    """只校验新日期分区的宽度；覆盖率不足抛 ValueError 拒写。"""
    existing = existing_partition_dates(out_dir)
    new_dates = sorted({d for d in df["date"].to_list() if d not in existing})
    if not new_dates:
        return []
    for d in new_dates:
        width = df.filter(pl.col("date") == d)["asset"].n_unique()
        ratio = width / max(1, expected_assets)
        if ratio < min_coverage:
            raise ValueError(
                f"新分区 {d} 覆盖率 {ratio:.1%} ({width}/{expected_assets}) "
                f"< 阈值 {min_coverage:.0%}，拒写残缺分区")
    return new_dates


def finalize_phase(kind: str, layout: DataLayout, event_log,
                   verify: bool = False, expected_assets: Optional[int] = None,
                   min_coverage: float = DEFAULT_MIN_COVERAGE) -> int:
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

    out_dir = layout.source_parquet_dir(source_id)
    source = ParquetDataSource(str(out_dir), event_log=event_log)
    batch_id = f"{source_id}_incremental"
    new_dates = assert_new_partition_coverage(
        df, out_dir,
        expected_assets=expected_assets or len(load_codes(layout)),
        min_coverage=min_coverage,
    )
    if not new_dates:
        print(f"[{kind}] 无新日期分区，跳过（旧分区不动）")
        return 0
    new_df = df.filter(pl.col("date").is_in(new_dates))
    source.append_partitioned(new_df, batch_id=batch_id)
    print(f"[{kind}] 追加 {len(new_dates)} 个新分区 / {new_df.height} 行 -> "
          f"{out_dir}（append_partitioned 留事件）")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--kind", choices=list(KIND_SPECS) + ["all"], default="all")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--finalize", action="store_true")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--incremental", action="store_true",
                    help="只拉缓存最大日期+1~--end，并追加新分区（路线 B 日更）")
    ap.add_argument("--start", default=None, help="全量模式起始日 YYYYMMDD")
    ap.add_argument("--end", default=None, help="截止日 YYYYMMDD，默认当天")
    ap.add_argument("--min-coverage", type=float, default=DEFAULT_MIN_COVERAGE,
                    help="新分区最低覆盖率阈值（相对全市场标的数）")
    ap.add_argument("--interval", type=float, default=0.05)
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args()

    layout = DataLayout().ensure_dirs()
    event_log = SqliteEventLog(
        str(layout.events_dir / "fetch_ftshare_all_events.db"))
    kinds = list(KIND_SPECS) if args.kind == "all" else [args.kind]
    end = args.end or today_yyyymmdd()

    # 旧版 --finalize 单独调用只做落盘；路线 B 的
    # --incremental --finalize 则先续拉再追加新分区（避免编排漏拉）。
    if args.finalize and not args.incremental:
        expected = len(load_codes(layout, args.limit)) if args.limit else None
        for kind in kinds:
            rc = finalize_phase(kind, layout, event_log, verify=args.verify,
                                expected_assets=expected,
                                min_coverage=args.min_coverage)
            if rc != 0:
                return rc
        return 0

    codes = load_codes(layout, args.limit)
    print(f"标的清单 {len(codes)} 只，起始 {codes[:3]} ... {codes[-3:]}")
    for kind in kinds:
        rc = fetch_phase(kind, codes, layout, args.interval, args.workers,
                         event_log, start=args.start, end=end,
                         incremental=args.incremental)
        if rc and not args.resume:
            print(f"[{kind}] 有失败项，可用 --resume 重试")
        if args.finalize:
            expected = len(codes) if args.limit else None
            frc = finalize_phase(kind, layout, event_log, verify=args.verify,
                                 expected_assets=expected,
                                 min_coverage=args.min_coverage)
            if frc != 0:
                return frc
    return 0


if __name__ == "__main__":
    sys.exit(main())
