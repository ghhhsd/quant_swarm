"""
用智兔数据构建 fused 单表（v6.2 最优方案）。

为什么新建而不直接改 fuse_sources.py（v5.13 六源融合）：
- 六源融合以腾讯价量为基准，腾讯 qfq 负价坑 + 12 年 raw 只补到 25/30，
  且市值靠新浪股本 × 标定系数构造；
- 智兔单源即提供：2001 起全历史价量（fr 等比复权无负价）+ PIT 股本构造市值
  （对拍官方 1.000000）+ 带披露日的财报指标（与东财逐项一致）。
- 本脚本以智兔价量为基准，保留 baostock 估值/财报缺失补丁、东财 f52
  资金流（120 天），产出完整 fused 表。

设计纪律：
- 数据源来自外部、由用户负责；项目只认 fused 单表（用户决策 2026-11-29）。
- 财报字段 PIT：智兔 plrq 作 announce_date，绝不 ffill。
- main_net_inflow 只认东财 f52，不用智兔口径拼接（跨源口径不可比）。
- 不破坏旧 fused：默认写 fused_zhitu；--promote 才覆盖 fused。

数据流：
1) 智兔：load_history(30只, years=12, adjust=fr) → 价量/市值/换手率/停牌
2) 智兔：load_fundamental_series(30只, years=12) → roe/gross_margin/营收增速 PIT
3) baostock L1：pe/pb/ps 估值补丁（智兔无历史估值）
4) 东财 L1：main_net_inflow（f52，120 天）
5) MultiSourceAligner 融合 → 写 fused_zhitu（write_partitioned）/ 增量追加

用法：
    python scripts/build_fused_zhitu.py --fetch-only      # 只拉智兔 raw 缓存
    python scripts/build_fused_zhitu.py                   # 拉+融合+写 fused_zhitu
    python scripts/build_fused_zhitu.py --promote         # 覆盖写 fused
    python scripts/build_fused_zhitu.py --codes 600519,000001  # 小样本验证
"""
import argparse
import sys
import time
from datetime import date, timedelta
from pathlib import Path

# 独立脚本自包含引导：把仓库 src 提到 sys.path 最前，避开 .venv/core 影子包
_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _SRC in sys.path:
    sys.path.remove(_SRC)
sys.path.insert(0, _SRC)

import polars as pl

from quant_swarm.core.data import DataLayout, IngestPipeline
from quant_swarm.core.data.aligner import MultiSourceAligner
from quant_swarm.core.data.parquet_source import ParquetDataSource
from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.core.data.zhitu_source import ZhituDataSource

DEFAULT_CODES = [
    "300308", "300502", "688825", "688256", "300750", "300394",
    "688981", "002384", "300476", "601138", "002463", "603986",
    "300059", "601899", "688012", "600183", "688347", "000725",
    "688041", "688008", "688498", "002475", "002242", "002371",
    "600036", "300604", "603259", "600487", "600519", "600410",
]

RAW_KIND = "zhitu_12y"
NEW_SOURCE_ID = "fused_zhitu"


def fetch_zhitu_raw(codes, years, layout, event_log, interval=0.25):
    """智兔 raw 断点续拉：价量与财报分别缓存。"""
    price_dir = layout.raw_dir / RAW_KIND / "price"
    fund_dir = layout.raw_dir / RAW_KIND / "fundamental"
    price_dir.mkdir(parents=True, exist_ok=True)
    fund_dir.mkdir(parents=True, exist_ok=True)
    src = ZhituDataSource(request_interval=interval, event_log=event_log)
    fetched_price = fetched_fund = failed = 0
    for i, code in enumerate(codes):
        pcache = price_dir / f"{code}.parquet"
        fcache = fund_dir / f"{code}.parquet"
        if pcache.exists() and fcache.exists():
            continue
        try:
            if not pcache.exists():
                price = src.load_history([code], years=years, adjust="fr")
                if price.height:
                    price.write_parquet(pcache)
                    fetched_price += 1
            if not fcache.exists():
                fund = src.load_fundamental_series([code], years=years)
                if fund.height:
                    fund.write_parquet(fcache)
                    fetched_fund += 1
        except Exception as exc:
            msg = str(exc)[:120]
            print(f"[zhitu {i+1}/{len(codes)}] {code}: 失败 {msg}")
            # 额度错误直接停止整轮（不得静默跳过留下永久缺口）
            if any(k in msg for k in ("额度用尽", "证书无效", "频率超限")):
                print("证书/额度错误，停止本轮（下次额度恢复后续拉）")
                break
            failed += 1
            continue
    print(f"[zhitu] 本轮缓存价量 {fetched_price}，财报 {fetched_fund}，失败 {failed}")
    return 0


def load_raw_frames(codes, layout):
    """从 raw 缓存读回价量/财报长表。"""
    price_dir = layout.raw_dir / RAW_KIND / "price"
    fund_dir = layout.raw_dir / RAW_KIND / "fundamental"
    prices, funds = [], []
    missing = []
    for code in codes:
        p = price_dir / f"{code}.parquet"
        f = fund_dir / f"{code}.parquet"
        if p.exists():
            prices.append(pl.read_parquet(p))
        else:
            missing.append(f"{code}(price)")
        if f.exists():
            funds.append(pl.read_parquet(f))
    if missing:
        print(f"警告：{len(missing)} 只缺价量缓存: {missing[:5]}")
    price_df = (pl.concat(prices, how="vertical").sort(["date", "asset"])
                if prices else pl.DataFrame())
    fund_df = (pl.concat(funds, how="vertical").sort(["date", "asset"])
               if funds else pl.DataFrame())
    return price_df, fund_df


def load_aux_from_l1(layout, pipeline, start=None, end=None):
    """辅助表：baostock 估值补丁 + 东财 f52 资金流。缺表则空。"""
    aux = {}
    for sid in ("baostock_valuation", "eastmoney_capital_flow"):
        try:
            aux[sid] = pipeline.load_parquet(sid, start, end)
        except Exception as exc:
            print(f"辅助表 {sid} 不可用（跳过）：{str(exc)[:80]}")
            aux[sid] = pl.DataFrame()
    return aux


def _clear_partitions(out_dir: Path) -> int:
    """重建场景：显式删除目标表的旧日期分区（只删 date=* 目录）。"""
    import shutil
    if not out_dir.exists():
        return 0
    n = 0
    for p in out_dir.iterdir():
        if p.is_dir() and p.name.startswith("date="):
            shutil.rmtree(p)
            n += 1
    # manifest 一并清掉，避免与新数据版本不符
    for p in out_dir.glob("manifest*"):
        p.unlink(missing_ok=True)
    return n


def build_fused(codes, years, layout, event_log, promote=False, start=None,
                end=None, rebuild=False):
    price_df, fund_df = load_raw_frames(codes, layout)
    if price_df.height == 0:
        print("无智兔价量缓存，先运行 --fetch-only 或去掉 --fetch-only")
        return 1
    # 按窗口截断
    if start:
        start_d = date.fromisoformat(start)
        price_df = price_df.filter(pl.col("date") >= start_d)
    if end:
        end_d = date.fromisoformat(end)
        price_df = price_df.filter(pl.col("date") <= end_d)

    pipeline = IngestPipeline(layout, event_log=event_log)
    aux = load_aux_from_l1(layout, pipeline, start, end)
    # 财报 PIT 表（智兔 plrq 作 announce_date）
    if fund_df.height:
        aux["zhitu_fundamental_pit"] = fund_df

    aligner = MultiSourceAligner(event_log=event_log)
    fused = aligner.align(price_df, aux).df
    print(f"融合完成：{fused.height} 行，{fused['asset'].n_unique()} 只，"
          f"{fused['date'].n_unique()} 天，{len(fused.columns)} 字段")
    print(f"字段：{sorted(fused.columns)}")

    sid = "fused" if promote else NEW_SOURCE_ID
    out_dir = layout.source_parquet_dir(sid)
    if rebuild:
        n = _clear_partitions(out_dir)
        print(f"--rebuild：已清理 {sid} 的 {n} 个旧分区")
    source = ParquetDataSource(str(out_dir), event_log=event_log)
    source.write_partitioned(fused, batch_id=f"{sid}_zhitu")
    print(f"已写入 L1: {out_dir}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--years", type=int, default=12)
    parser.add_argument("--codes", type=str, default=None)
    parser.add_argument("--fetch-only", action="store_true")
    parser.add_argument("--promote", action="store_true",
                        help="覆盖写 fused（默认写 fused_zhitu，不破坏旧表）")
    parser.add_argument("--rebuild", action="store_true",
                        help="重建：先清理目标表旧分区再写入（分区级不可变，需显式）")
    parser.add_argument("--start", type=str, default=None)
    parser.add_argument("--end", type=str, default=None)
    args = parser.parse_args()

    layout = DataLayout().ensure_dirs()
    event_log = SqliteEventLog(
        str(layout.events_dir / "fused_zhitu_events.db"))
    codes = args.codes.split(",") if args.codes else DEFAULT_CODES
    print(f"智兔融合：{len(codes)} 只，目标 {args.years} 年，"
          f"promote={args.promote}")

    if not args.fetch_only:
        fetch_zhitu_raw(codes, args.years, layout, event_log)
    if args.fetch_only:
        return 0
    return build_fused(codes, args.years, layout, event_log, args.promote,
                       args.start, args.end, args.rebuild)


if __name__ == "__main__":
    sys.exit(main())
