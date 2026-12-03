"""同花顺 dump 与项目 fused 表的对拍校验（v6.24）。

用途：接入同花顺全市场日线前，先证明两边在不复权口径上一致。

关键陷阱（本脚本第一版踩过）：
    同花顺 date_ms 是「Asia/Shanghai 零点」的 epoch 毫秒，
    即 UTC 前一日 16:00。直接用 `date_ms // 86400000` 转日期会整体早一天，
    从而误判成「成交量错位一日」的假 bug。正确做法是 `(date_ms + 8h) // 86400000`。

校验项：
    A. volume / amount 同日一致性（不复权，必须 100% 相等）
    B. close 比值形态（fused/ths），判定 fused 的复权口径
    C. 每日覆盖率

用法：
    python scripts/compare_ths_fused.py
    python scripts/compare_ths_fused.py --dump D:\\quant_data\\raw\\ths_dump\\2026-12-04\\daily-k.parquet
"""
from __future__ import annotations

import argparse
from pathlib import Path

import polars as pl

DEFAULT_DUMP = Path(r"D:\quant_data\raw\ths_dump\2026-12-04\daily-k.parquet")
FUSED_DIRS = ("fused", "fused_hfq")
PARQUET_ROOT = Path(r"D:\quant_data\parquet")
CST_OFFSET_MS = 8 * 3600 * 1000  # UTC+8


def load_ths(path: Path) -> pl.DataFrame:
    """读取同花顺日K导出，日期按 UTC+8 还原。"""
    return (
        pl.scan_parquet(str(path))
        .select([
            pl.col("thscode").alias("asset"),
            ((pl.col("date_ms") + CST_OFFSET_MS) // 86_400_000).cast(pl.Date).alias("date"),
            pl.col("close_price").alias("c_ths"),
            pl.col("volume").alias("v_ths"),
            pl.col("turnover").alias("a_ths"),
        ])
        .collect()
    )


def load_fused(name: str) -> pl.DataFrame:
    p = PARQUET_ROOT / name
    return (
        pl.scan_parquet(str(p / "**/*.parquet"))
        .select(["date", "asset", "close", "volume", "amount"])
        .collect()
    )


def check(name: str, fuse: pl.DataFrame, ths: pl.DataFrame) -> dict:
    j = fuse.join(ths, on=["asset", "date"], how="inner")

    out: dict = {"table": name, "joined_rows": len(j), "assets": j["asset"].n_unique()}

    # A. volume / amount 同日一致
    for left, right, label in (("volume", "v_ths", "volume"), ("amount", "a_ths", "amount")):
        sub = j.filter(pl.col(left).is_not_null() & pl.col(right).is_not_null())
        if len(sub) == 0:
            out[f"{label}_eq1_pct"] = None
            continue
        ratio = sub[left] / sub[right]
        out[f"{label}_n"] = len(sub)
        out[f"{label}_eq1_pct"] = round((ratio.round(3) == 1.0).sum() / len(sub) * 100, 2)
        out[f"{label}_tol0_1_pct"] = round(((ratio - 1).abs() < 0.001).sum() / len(sub) * 100, 2)

    # B. close 比值形态
    jc = j.filter(pl.col("c_ths").is_not_null() & (pl.col("c_ths") > 0))
    if len(jc):
        jc = jc.with_columns((pl.col("close") / pl.col("c_ths")).alias("r"))
        g = jc.group_by("asset").agg([
            pl.col("r").min().alias("rmin"),
            pl.col("r").max().alias("rmax"),
            pl.col("r").last().alias("rlast"),
        ])
        out["close_ratio_eq1_pct"] = round((jc["r"].round(3) == 1.0).sum() / len(jc) * 100, 2)
        out["assets_rlast_eq1"] = int((g["rlast"].round(3) == 1.0).sum())
        out["assets_total"] = len(g)
        # 口径分裂：末期比值显著偏离 1 的标的
        odd = g.filter((pl.col("rlast") - 1).abs() > 0.01).sort("rlast", descending=True)
        out["odd_assets"] = odd.height
        out["odd_sample"] = odd.head(5).to_dicts()
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="同花顺 dump vs fused 对拍")
    ap.add_argument("--dump", type=Path, default=DEFAULT_DUMP)
    ap.add_argument("--tables", nargs="+", default=list(FUSED_DIRS))
    args = ap.parse_args(argv)

    if not args.dump.exists():
        raise SystemExit(f"dump 不存在: {args.dump}")
    ths = load_ths(args.dump)
    print(f"[dump] {args.dump.name}  {len(ths)} 行  {ths['date'].min()} ~ {ths['date'].max()}\n")

    for name in args.tables:
        p = PARQUET_ROOT / name
        if not p.exists():
            print(f"[skip] {name} 不存在")
            continue
        res = check(name, load_fused(name), ths)
        print(f"=== {res['table']} ===")
        print(f"  join 行数 {res['joined_rows']:,} | 标的 {res['assets']}")
        for lbl in ("volume", "amount"):
            if res.get(f"{lbl}_eq1_pct") is not None:
                print(f"  {lbl:6s} n={res[f'{lbl}_n']:>6,}  同日==1.0: {res[f'{lbl}_eq1_pct']:6.2f}%"
                      f"  |误差|<0.1%: {res[f'{lbl}_tol0_1_pct']:6.2f}%")
        print(f"  close  同日==1.0: {res.get('close_ratio_eq1_pct')}%"
              f" | 末期比值==1 的标的: {res.get('assets_rlast_eq1')}/{res.get('assets_total')}")
        if res.get("odd_assets"):
            print(f"  ⚠️ 末期比值偏离 1 的标的 {res['odd_assets']} 只（疑似后复权口径）: "
                  f"{[d['asset'] for d in res['odd_sample']]}")
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
