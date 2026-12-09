"""拉取申万行业历史分类（akshare 免费源），落库为行业归属时点表。

来源：akshare `stock_industry_clf_hist_sw`（申万宏源研究-行业分类-全部行业分类）。
返回：每只标的在每个时间段的申万行业代码 + 生效日期（start_date）。

数据形态（2026-12-07 实测）：
- 12,942 行 / 5,944 只（覆盖全市场 + 历史退市股）
- industry_code 为 6 位申万代码，前 2 位 = 申万一级行业（38 个一级代码）
- start_date 为生效日期 → 可做时点行业归属（PIT）

用途：
- 行业中性化（neutralize.py 的 industry_neutralize 需要行业标签数组）
- 行业轮动 / 行业分类历史缺口（之前无解，此接口免费补齐）

输出：
- D:/quant_data/parquet/sw_industry_history/data.parquet
  字段：asset（带 .SH/.SZ/.BJ 后缀）/ start_date / sw_code（6位）/ sw_l1（一级前2位）
"""
from __future__ import annotations

import sys
from pathlib import Path

import polars as pl

OUT = Path("D:/quant_data/parquet/sw_industry_history")

# 数字代码 → 带后缀 asset 的映射（用价量主表建立唯一映射）
UNIVERSE = "D:/quant_data/parquet/market_daily_full/date=*/*.parquet"


def load_asset_map() -> dict[str, str]:
    """6 位数字代码 → asset（带后缀）的映射。"""
    lf = pl.scan_parquet(UNIVERSE)
    assets = lf.select("asset").unique().collect()["asset"].to_list()
    m: dict[str, str] = {}
    for a in assets:
        code = a.split(".")[0]
        # 数字代码唯一映射（之前已验证无冲突）
        m.setdefault(code, a)
    return m


def main() -> None:
    import akshare as ak
    import warnings
    warnings.filterwarnings("ignore")

    print("拉取申万行业历史分类...", flush=True)
    df = ak.stock_industry_clf_hist_sw()
    d = pl.DataFrame(df)
    print(f"原始 {d.height} 行 / {d['symbol'].n_unique()} 只", flush=True)

    # symbol 是 6 位字符串，映射到 asset
    amap = load_asset_map()
    d = d.with_columns(
        pl.col("symbol").cast(pl.Utf8).replace_strict(amap, default=None).alias("asset"),
        pl.col("industry_code").cast(pl.Utf8).alias("sw_code"),
        pl.col("start_date").cast(pl.Utf8).alias("start_date"),
    )
    d = d.with_columns(
        pl.col("sw_code").str.slice(0, 2).alias("sw_l1"),
    )
    # 只保留能映射到全市场清单的（剔除纯历史退市股或无后缀映射失败的）
    before = d.height
    d = d.filter(pl.col("asset").is_not_null())
    print(f"映射后 {d.height} 行（剔除无后缀映射 {before - d.height} 行）", flush=True)

    d = d.select(["asset", "start_date", "sw_code", "sw_l1"]).sort(
        ["asset", "start_date"]
    )

    OUT.mkdir(parents=True, exist_ok=True)
    d.write_parquet(OUT / "data.parquet")
    print(f"落盘 {OUT / 'data.parquet'}：{d.height} 行 / {d['asset'].n_unique()} 只", flush=True)

    # 覆盖率统计
    print(f"申万一级数: {d['sw_l1'].n_unique()}", flush=True)
    print(f"最新一期各标的当前行业（按 start_date 取最后一条）覆盖: ", flush=True)
    latest = d.sort(["asset", "start_date"]).group_by("asset").last()
    print(f"  {latest.height} 只有当前行业归属", flush=True)


if __name__ == "__main__":
    main()
