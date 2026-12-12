"""
把 fused 价格口径统一为 hfq（等比后复权），并用 12 年缓存补齐深度。

背景（2026-11-30 决策）：
- 旧 fused 价格是腾讯 qfq（等差复权），在 600519/600036 等高分红老股
  2014~2018 出现负价；hfq/qfq 比值在 6.39~7.19 波动，非恒定，不能混拼。
- 12y raw 缓存（tencent_12y）是 hfq 等比复权，30 只齐全、零负价、2014 起；
  其 volume/amount 与 fused 完全一致（未被复权改写，是真实成交数据）。
- ftshare_valuation L1 的 market_cap/pe/pb/ps 已覆盖 30 只 12 年（2014-12-01 起），
  市值由新浪股本 × 腾讯不复权价 × 标定系数构造，是正确的真实口径。

统一规则：
- open/high/low/close/pre_close/returns 全部用 hfq（returns 从 hfq close 重算，
  保证与价格口径自洽；pre_close = 前一日 hfq close）。
- volume/amount 直接用 12y 缓存的真实值（不随复权变化）。
- market_cap/pe_ratio/pb_ratio/ps_ratio 从 ftshare_valuation 补（12 年）。
- turnover/announce_date/report_date/roe/gross_margin/yoy_revenue_growth/
  main_net_inflow 从旧 fused 重叠期补；早期无数据则为 null（不编造）。
- 财报字段保持 PIT，绝不 ffill；main_net_inflow 只认东财 f52，不跨源拼接。

设计纪律：
- 默认写 fused_hfq（不破坏旧 fused）；--promote 才覆盖 fused；
  --rebuild 显式清理目标表旧分区（分区不可变红线）。

用法：
    python scripts/unify_fused_hfq.py                  # 写 fused_hfq
    python scripts/unify_fused_hfq.py --promote        # 覆盖写 fused（先 --rebuild）
    python scripts/unify_fused_hfq.py --rebuild        # 清理目标表旧分区后写
"""
import argparse
import sys
from pathlib import Path

_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _SRC in sys.path:
    sys.path.remove(_SRC)
sys.path.insert(0, _SRC)

import polars as pl

from quant_swarm.core.data import DataLayout
from quant_swarm.core.data.parquet_source import ParquetDataSource
from quant_swarm.core.event_log import SqliteEventLog

# 契约 21 字段（与 fused 一致，date/asset 为索引）
CONTRACT = [
    "date", "asset", "open", "high", "low", "close", "volume", "returns",
    "amount", "pre_close", "turnover", "pe_ratio", "pb_ratio", "ps_ratio",
    "market_cap", "announce_date", "report_date", "roe", "gross_margin",
    "yoy_revenue_growth", "main_net_inflow",
]


def _suffix(code: str) -> str:
    return f"{code}.SH" if code.startswith("6") else f"{code}.SZ"


def _read_partitioned(layout, source_id: str) -> pl.DataFrame:
    p = layout.source_parquet_dir(source_id)
    fs = sorted(str(x) for x in p.glob("date=*/data.parquet"))
    if not fs:
        return pl.DataFrame()
    return pl.read_parquet(fs)


def _read_raw_fundamental(layout) -> pl.DataFrame:
    """从智兔 raw 缓存读回财报 PIT（date=announce_date=披露日）。"""
    fund_dir = layout.raw_dir / "zhitu_12y" / "fundamental"
    fs = sorted(fund_dir.glob("*.parquet"))
    if not fs:
        return pl.DataFrame()
    return pl.concat([pl.read_parquet(f) for f in fs], how="vertical")


def _read_raw_12y(layout, kind: str) -> pl.DataFrame:
    """读 12y raw 缓存（扩池 100 只），字段与同名 L1 表一致。

    v6.4 续（2026-12-01）：fetch_12y_history.py 拉的是 raw/{kind}_12y/，
    不是 L1 分区表。扩池后 L1 仍只有 30 只，若只读 L1 会让新增 70 只的
    估值/成交额全空。优先读 12y raw（100 只），L1 作为后备。
    """
    raw_dir = layout.raw_dir / f"{kind}_12y"
    fs = sorted(raw_dir.glob("*.parquet"))
    if not fs:
        return pl.DataFrame()
    return pl.concat([pl.read_parquet(f) for f in fs],
                     how="vertical_relaxed")


def _clear_partitions(out_dir: Path) -> int:
    parts = list(out_dir.glob("date=*"))
    import shutil
    for p in parts:
        shutil.rmtree(p)
    return len(parts)


def build_unified(layout: DataLayout, promote: bool = False,
                  rebuild: bool = False, codes=None,
                  *, event_log) -> int:
    # 1) 12y hfq 价量基底
    cache = layout.raw_dir / "tencent_12y"
    files = sorted(cache.glob("*.parquet"))
    if codes:
        wanted = {c if c.isdigit() else c.split(".")[0] for c in codes}
        files = [f for f in files if f.stem in wanted]
    if not files:
        print("无 12y hfq 缓存，先运行 fetch_12y_history.py --kind price")
        return 1
    frames = []
    for f in files:
        d = pl.read_parquet(f)
        d = d.with_columns(pl.lit(_suffix(f.stem)).alias("asset"))
        frames.append(d)
    px = pl.concat(frames, how="vertical")
    px = px.with_columns(pl.col("date").cast(pl.Date))
    # 只在 hfq 价格上重算收益率与前收，保证与口径自洽
    px = px.sort(["asset", "date"]).with_columns([
        pl.col("close").shift(1).over("asset").alias("pre_close"),
        (pl.col("close") / pl.col("close").shift(1).over("asset") - 1.0)
        .alias("returns"),
    ])
    px = px.select(["date", "asset", "open", "high", "low", "close", "volume",
                    "returns", "pre_close"])
    print(f"12y hfq 基底：{px.height} 行、{px['asset'].n_unique()} 只、"
          f"{px['date'].min()} ~ {px['date'].max()}")

    # 2) ftshare 估值/市值（L1 分区表；扩池新增标的需先物化 ftshare_valuation）
    fv = _read_partitioned(layout, "ftshare_valuation")
    if fv.height:
        fv = fv.with_columns(pl.col("date").cast(pl.Date)).select(
            ["date", "asset", "pe_ratio", "pb_ratio", "ps_ratio", "market_cap"])
    # 2b) baostock 真实成交额 amount + 估值（腾讯日线无成交额，不可编造近似值）
    # 优先 12y raw（扩池 100 只），L1 仅作后备（30 只旧数据）
    bv = _read_raw_12y(layout, "baostock_val")
    if bv.height == 0:
        bv = _read_partitioned(layout, "baostock_valuation")
    if bv.height:
        bv = bv.with_columns(pl.col("date").cast(pl.Date)).select(
            ["date", "asset", "amount", "turnover", "pe_ratio",
             "pb_ratio", "ps_ratio"])
    # 3) 智兔财报 PIT（30 只、2014 起，补前 6 年缺口）—— 稀疏点披露，不 ffill
    fund = _read_raw_fundamental(layout)
    if fund.height:
        fund = fund.with_columns(pl.col("date").cast(pl.Date)).select(
            ["date", "asset", "announce_date", "roe", "gross_margin",
             "yoy_revenue_growth"])
    # 4) 旧 fused 的换手率/资金流/report_date（重叠期；report_date 为契约外冗余，
    #    只用 announce_date 做 PIT，前 6 年留空不影响正确性）
    old = _read_partitioned(layout, "fused")
    if old.height:
        old = old.with_columns(pl.col("date").cast(pl.Date)).select(
            ["date", "asset", "report_date", "main_net_inflow"])

    # 市值只用 ftshare 的 market_cap（L1）；估值 pe/pb/ps/turnover 用
    # baostock 12y raw（100 只覆盖），避免同名列 join 冲突与 L1 30 只缺口。
    if fv.height:
        fv = fv.select(["date", "asset", "market_cap"])
    out = px
    for extra in (fv, bv, fund, old):
        if extra.height:
            out = out.join(extra, on=["date", "asset"], how="left")

    # 4) 契约字段补齐 + 类型对齐
    for c in CONTRACT:
        if c not in out.columns:
            out = out.with_columns(pl.lit(None).alias(c))
    out = out.select(CONTRACT).sort(["date", "asset"])
    for c in ["open", "high", "low", "close", "volume", "returns", "amount",
              "pre_close", "turnover", "pe_ratio", "pb_ratio", "ps_ratio",
              "market_cap", "roe", "gross_margin", "yoy_revenue_growth",
              "main_net_inflow"]:
        out = out.with_columns(pl.col(c).cast(pl.Float64))
    for c in ["announce_date", "report_date"]:
        out = out.with_columns(pl.col(c).cast(pl.Date))

    # 5) 硬校验：无负价、无重复 (date,asset)
    bad = out.filter(pl.col("close") <= 0).height
    if bad:
        raise ValueError(f"hfq 价格出现非正值 {bad} 行，中止落盘")
    if out.select(["date", "asset"]).is_duplicated().any():
        raise ValueError("(date,asset) 重复，中止落盘")

    sid = "fused" if promote else "fused_hfq"
    out_dir = layout.source_parquet_dir(sid)
    if rebuild:
        n = _clear_partitions(out_dir)
        print(f"--rebuild：已清理 {sid} 的 {n} 个旧分区")
    ParquetDataSource(str(out_dir), event_log=event_log).write_partitioned(
        out, batch_id=f"{sid}_hfq")

    print(f"已写入 L1: {out_dir}")
    print(f"shape={out.shape} assets={out['asset'].n_unique()} "
          f"date={out['date'].min()} ~ {out['date'].max()}")
    print(f"market_cap 非空 {out['market_cap'].null_count()}/{out.height} 空")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--promote", action="store_true", help="覆盖写 fused（默认 fused_hfq）")
    ap.add_argument("--rebuild", action="store_true", help="清理目标表旧分区后写入")
    ap.add_argument("--codes", type=str, default=None)
    args = ap.parse_args()
    layout = DataLayout().ensure_dirs()
    event_log = SqliteEventLog(
        str(layout.events_dir / "unify_fused_hfq_events.db"))
    codes = args.codes.split(",") if args.codes else None
    return build_unified(layout, args.promote, args.rebuild, codes,
                         event_log=event_log)


if __name__ == "__main__":
    raise SystemExit(main())
