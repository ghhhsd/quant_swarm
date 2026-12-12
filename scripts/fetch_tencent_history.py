"""
腾讯历史日线拉取 + 落盘脚本（v5.9，稳健版）。

突破悟道 MCP 的 150 根深度 + 50 次/天额度限制，拉 6 年历史落盘 L1。

两阶段设计（抗 WAF 中断 + 满足分区不可变）：
  阶段1 拉取：逐只拉，每只成功即存 raw/<code>.parquet（断点续拉，已缓存跳过）
  阶段2 落盘：全部拉完后合并成一张表，一次性走 write_partitioned 落 L1
              （分区级不可变要求所有股票共享日期时一次写入）

用法：
    python scripts/fetch_tencent_history.py              # 拉全部 30 只
    python scripts/fetch_tencent_history.py --codes 600519,000001
    python scripts/fetch_tencent_history.py --years 8
    python scripts/fetch_tencent_history.py --finalize    # 只做阶段2（合并已缓存的）

关键约束（实测）：
1. 单次 ≤640 根 → 自动分段（每段 ≤700 自然日），6 年分 4 段。
2. qfq 基准全局固定，分段拼接无跳变。
3. 字段 O,C,H,L（非 OHLC）；成交量科创板是股、其余是手。
4. web.ifzq.gtimg.cn 密集请求触发 WAF 501 → 优先用两个备胎入口。
5. 请求间隔默认 0.8s；被封时优雅停止，已缓存数据不丢。
"""
import argparse
import sys
import time
from pathlib import Path

import polars as pl

from quant_swarm.core.data import TencentDataSource, DataLayout, IngestPipeline
from quant_swarm.core.backtest.oos_slice import generate_oos_batches
from quant_swarm.core.event_log import SqliteEventLog


DEFAULT_CODES = [
    "300308", "300502", "688825", "688256", "300750", "300394",
    "688981", "002384", "300476", "601138", "002463", "603986",
    "300059", "601899", "688012", "600183", "688347", "000725",
    "688041", "688008", "688498", "002475", "002242", "002371",
    "600036", "300604", "603259", "600487", "600519", "600410",
]


def fetch_phase(codes, years, interval, layout, event_log):
    """阶段1：逐只拉取并缓存到 raw/。"""
    raw_dir = layout.raw_dir / "tencent"
    raw_dir.mkdir(parents=True, exist_ok=True)
    src = TencentDataSource(request_interval=interval, max_retries=2,
                           event_log=event_log)
    fetched, failed = 0, []
    for i, code in enumerate(codes):
        cache = raw_dir / f"{code}.parquet"
        if cache.exists():
            print(f"[{i+1}/{len(codes)}] {code}: 已缓存，跳过")
            continue
        try:
            df = src.load_history([code], years=years, adjust="qfq")
        except Exception as e:
            msg = str(e)[:100]
            print(f"[{i+1}/{len(codes)}] {code}: 失败 {msg}")
            failed.append(code)
            if "501" in msg or "均不可用" in msg:
                print("  检测到风控/限流，停止本轮（已缓存数据安全，重跑续拉）")
                break
            continue
        if df.height == 0:
            print(f"[{i+1}/{len(codes)}] {code}: 无数据")
            continue
        df.write_parquet(cache)
        fetched += 1
        print(f"[{i+1}/{len(codes)}] {code}: 缓存 {df.height} 行, "
              f"{df['date'].n_unique()} 天")
    print(f"阶段1完成：本轮新缓存 {fetched} 只，失败 {len(failed)} 只")
    return failed


def finalize_phase(layout, event_log, source_id="tencent_price"):
    """阶段2：合并 raw 缓存 → 一次性落 L1。"""
    raw_dir = layout.raw_dir / "tencent"
    files = sorted(raw_dir.glob("*.parquet"))
    if not files:
        print("raw 缓存为空，无法落盘")
        return 1
    frames = [pl.read_parquet(f) for f in files]
    df = pl.concat(frames, how="vertical").sort(
        ["date", "asset"]
    ).unique(subset=["date", "asset"], keep="last")
    print(f"合并 {len(frames)} 只 → {df.height} 行, "
          f"{df['asset'].n_unique()} 只, {df['date'].n_unique()} 天")

    n_days = df["date"].n_unique()
    batches = generate_oos_batches(n_days)
    print(f"OOS 批次：{len(batches)} 个"
          + ("（足够样本外验证）" if len(batches) >= 5 else "（偏少）"))

    pipeline = IngestPipeline(layout, event_log=event_log)
    result = pipeline.ingest_dataframe(
        df, source_id=source_id, batch_id="tencent_full",
    )
    print("落盘完成：", result.to_dict())
    return 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--codes", type=str, default=None)
    parser.add_argument("--years", type=float, default=6.0)
    parser.add_argument("--interval", type=float, default=0.8)
    parser.add_argument("--finalize", action="store_true",
                        help="只做阶段2：合并已缓存数据落盘")
    args = parser.parse_args()

    layout = DataLayout().ensure_dirs()
    event_log = SqliteEventLog(
        str(layout.events_dir / "fetch_tencent_history_events.db"))
    codes = args.codes.split(",") if args.codes else DEFAULT_CODES

    if args.finalize:
        return finalize_phase(layout, event_log)

    failed = fetch_phase(codes, args.years, args.interval, layout,
                         event_log)
    # 只有当本轮无失败、且已缓存覆盖全部目标代码时才落盘，避免分区冲突
    raw_dir = layout.raw_dir / "tencent"
    cached = {f.stem for f in raw_dir.glob("*.parquet")}
    if not failed and cached.issuperset(set(codes)):
        print("全部拉取完成，落盘 L1：")
        return finalize_phase(layout, event_log)
    print(f"缓存 {len(cached)}/{len(codes)} 只，尚未齐全；"
          f"待全部缓存后运行 --finalize 落盘（重跑本命令自动续拉）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
