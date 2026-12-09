#!/usr/bin/env python
"""用 efinance 拉取 A 股全市场财报真实披露日（公告日期）。

背景：巨潮财报公告接口被封禁后，财务 PIT 披露日只能走"法定截止日+2月缓冲"兜底。
efinance 的 get_all_company_performance 含「公告日期」字段，覆盖 2016 起 40 个报告期、
每期全市场约 5,588 只，是当前唯一能免费拿到真实披露日的通道。

关键坑（必须处理）：
  1. 「报告期」参数不是严格报告期，而是按披露时间归集——2016 年报里会混入
     2020 年才上市、补发历史财报的公司（公告日期晚于合理期限）。必须按
     "公告日期 ∈ [报告期末, 法定截止日+缓冲]" 过滤，否则补发财报会被误当 PIT。
  2. 股票代码是 6 位纯数字，需映射到 asset（.SH/.SZ/.BJ）格式，对齐价量主表。
  3. 公告日期是 datetime 字符串，统一转 YYYY-MM-DD。

输出：D:/quant_data/raw/efinance_report_dates/data.parquet
  asset, report_date, announce_date
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import polars as pl

RAW = Path("D:/quant_data/raw/efinance_report_dates")

# 法定披露截止日 + 安全缓冲（与 build_financials_full.py 的 STATUTORY 一致）
# 年报截止日为次年 4/30，这里用更宽的缓冲避免误杀延迟披露
STATUTORY_LIMIT = {
    "03-31": "06-30",   # 一季报：4/30 截止，缓冲到 6/30
    "06-30": "10-31",   # 中报：8/31 截止，缓冲到 10/31
    "09-30": "12-31",   # 三季报：10/31 截止，缓冲到 12/31
    "12-31": "06-30",   # 年报：次年 4/30 截止，缓冲到次年 6/30
}


def statutory_limit(report_date: str) -> str:
    """报告期末 -> 法定截止日+2月缓冲（年报用次年 6/30）。"""
    md = report_date[5:]
    y = int(report_date[:4])
    if md == "12-31":
        return f"{y + 1}-06-30"
    return f"{y}-{STATUTORY_LIMIT[md]}"


def load_universe() -> dict[str, str]:
    """价量主表 6 位数字代码 -> asset 格式映射。"""
    lf = pl.scan_parquet("D:/quant_data/parquet/market_daily_full/date=*/*.parquet")
    assets = lf.select("asset").unique().collect()["asset"].to_list()
    return {a.split(".")[0]: a for a in assets}


def fetch_period(ef, report_date: str, universe: dict[str, str]) -> pl.DataFrame:
    """拉单个报告期，清洗后返回 asset/report_date/announce_date。"""
    df = ef.stock.get_all_company_performance(report_date)
    if df is None or len(df) == 0:
        return pl.DataFrame()

    limit = statutory_limit(report_date)
    # 公告日期 -> YYYY-MM-DD 字符串
    out = pl.DataFrame({
        "code": df["股票代码"].astype(str).str.zfill(6),
        "announce_date": pl.Series(df["公告日期"]).cast(pl.Utf8).str.slice(0, 10),
    })
    # 映射到 asset，过滤掉不在全市场清单里的（如北交所/退市）
    out = out.with_columns(
        pl.col("code").map_elements(
            lambda c: universe.get(c), return_dtype=pl.Utf8).alias("asset")
    ).drop_nulls(subset=["asset"]).drop("code")

    # 过滤：公告日期必须在 [报告期末, 法定截止日+缓冲] 内
    out = out.filter(
        (pl.col("announce_date") >= report_date) &
        (pl.col("announce_date") <= limit)
    )
    return out.select(["asset", pl.lit(report_date).alias("report_date"),
                       "announce_date"])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="只拉前 N 个报告期（调试用）")
    ap.add_argument("--force", action="store_true", help="忽略已落盘，全量重拉")
    args = ap.parse_args()

    import efinance as ef
    import warnings
    warnings.filterwarnings("ignore")

    universe = load_universe()
    print(f"[universe] {len(universe)} assets")

    report_dates = [str(d) for d in ef.stock.get_all_report_dates()["报告日期"]]
    if args.limit:
        report_dates = report_dates[: args.limit]
    print(f"[periods] {len(report_dates)} 个报告期: {report_dates[0]} .. {report_dates[-1]}")

    # 断点续传：已完成的报告期跳过
    done_path = RAW / "done.txt"
    done = set()
    if done_path.exists():
        done = set(done_path.read_text().splitlines())

    all_rows = []
    for i, rp in enumerate(report_dates, 1):
        if rp in done and not args.force:
            continue
        try:
            part = fetch_period(ef, rp, universe)
        except Exception as e:
            print(f"[{i}/{len(report_dates)}] {rp} ERR {type(e).__name__}: {str(e)[:100]}",
                  flush=True)
            time.sleep(2.0)
            continue
        all_rows.append(part)
        # 逐期落盘，避免中断丢全部
        RAW.mkdir(parents=True, exist_ok=True)
        if part.height:
            part.write_parquet(RAW / f"report_date={rp}.parquet")
        with open(done_path, "a", encoding="utf-8") as f:
            f.write(rp + "\n")
        print(f"[{i}/{len(report_dates)}] {rp}: {part.height} 行（过滤后）", flush=True)
        time.sleep(0.6)  # 限速，避免触发反爬

    # 合并
    files = sorted(RAW.glob("report_date=*.parquet"))
    if files:
        merged = pl.concat([pl.read_parquet(f) for f in files])
        RAW.mkdir(parents=True, exist_ok=True)
        merged.write_parquet(RAW / "data.parquet")
        print(f"\n[done] {merged.height} rows / {merged['asset'].n_unique()} assets / "
              f"{merged['report_date'].n_unique()} periods")
        print(f"  announce_date range: {merged['announce_date'].min()} .. "
              f"{merged['announce_date'].max()}")
    else:
        print("[done] 无数据落盘")
    return 0


if __name__ == "__main__":
    sys.exit(main())
