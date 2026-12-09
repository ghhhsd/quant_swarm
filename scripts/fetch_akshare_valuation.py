#!/usr/bin/env python
"""AKShare 百度股市通：全市场个股估值回补（市盈率TTM + 总市值）。

目标：补 fused 主表 2010–2017 估值段（当前仅 0.3% 覆盖）。

口径（已对拍 §9.16）：
  - 市盈率(TTM) 与 fused pe_ratio 零偏差（中位差 ≤0.003），直接采信。
  - 总市值 单位亿元，与 fused market_cap 比值 1.0000，落盘时 ×1e8 对齐。
  - 市净率 不用（除权日未复权净资产导致短暂错位），本脚本不拉。

输出：D:/quant_data/raw/akshare_valuation/asset=XXXXXX.parquet
  每只一文件，字段 date / pe_ttm / market_cap，支持断点续传（跳过已完成标的）。

限速：默认 1.5 QPS，第三方站点（百度股市通），避免封禁。
"""
from __future__ import annotations

import argparse
import time
from pathlib import Path

import polars as pl

RAW = Path("D:/quant_data/raw/akshare_valuation")


def code_of(asset: str) -> str:
    return asset.split(".")[0]


def fetch_one(ak, code: str, min_qps: float) -> dict | None:
    """拉单只的 PE_TTM + 总市值，返回 dict 或 None（全空）。"""
    pe = ak.stock_zh_valuation_baidu(symbol=code, indicator="市盈率(TTM)", period="全部")
    time.sleep(1.0 / min_qps)
    mv = ak.stock_zh_valuation_baidu(symbol=code, indicator="总市值", period="全部")
    time.sleep(1.0 / min_qps)
    if pe is None or mv is None or pe.empty or mv.empty:
        return None
    df = (
        pe[["date", "value"]].rename(columns={"value": "pe_ttm"})
        .merge(mv[["date", "value"]].rename(columns={"value": "market_cap"}), on="date", how="outer")
    )
    df["date"] = pl.from_pandas(df["date"]).cast(pl.Utf8).to_pandas()
    # 市值亿元 -> 元
    df["market_cap"] = df["market_cap"] * 1e8
    return df


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--qps", type=float, default=1.5)
    ap.add_argument("--limit", type=int, default=0, help="调试：只处理前 N 只")
    args = ap.parse_args()

    import akshare as ak
    import warnings
    warnings.filterwarnings("ignore")

    RAW.mkdir(parents=True, exist_ok=True)

    lf = pl.scan_parquet("D:/quant_data/parquet/market_daily_full/date=*/*.parquet")
    assets = sorted(lf.select("asset").unique().collect()["asset"].to_list())

    tasks = []
    for a in assets:
        out = RAW / f"asset={a}.parquet"
        if out.exists():
            continue
        tasks.append(a)
    if args.limit:
        tasks = tasks[: args.limit]
    print(f"pending={len(tasks)} qps={args.qps} est_hours={len(tasks)*2/args.qps/3600:.1f}",
          flush=True)

    t0 = time.time()
    done = empty = failed = 0
    for i, a in enumerate(tasks, 1):
        code = code_of(a)
        out = RAW / f"asset={a}.parquet"
        try:
            df = fetch_one(ak, code, args.qps)
            if df is not None and len(df) > 0:
                pl.from_pandas(df).write_parquet(out)
                done += 1
            else:
                empty += 1
        except Exception as e:
            failed += 1
            if failed <= 10:
                print(f"FAIL {a}: {type(e).__name__}: {str(e)[:120]}", flush=True)
            # 单只失败不阻塞，继续
        if i % 200 == 0:
            el = time.time() - t0
            print(f"progress={i}/{len(tasks)} done={done} empty={empty} failed={failed} "
                  f"elapsed={el/60:.1f}min eta={el/i*(len(tasks)-i)/60:.0f}min", flush=True)

    print(f"DONE done={done} empty={empty} failed={failed} "
          f"elapsed={(time.time()-t0)/60:.1f}min", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
