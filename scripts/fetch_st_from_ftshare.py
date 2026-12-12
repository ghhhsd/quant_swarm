"""
用 FTShare 历史 ST 状态接口重建全市场 ST 区间表（v6.25）。

为什么替换巨潮公告解析：
    巨潮方案要逐只拉 category + 两个 searchkey 三路公告，5,583 只耗时 2.4 小时；
    且 pageSize>30 会被静默截断、pageNum 失效，需专门翻页修复。
    FTShare ft_v1_stock_st_history 直接返回结构化区间：
      publish_date / start_date / end_date / st_type / delist_end / reason
    50 只/批，112 批即可覆盖全市场，且已验证与已知案例一致：
      000898 *ST鞍钢 2013-03-29 ~ 2014-04-09
      600871 *ST仪化 2014-03-31 ~ 2015-03-30、*ST油服 2018-03-29 ~ 2019-04-01

输出 schema 与 cninfo_source.build_st_intervals 完全一致：
    (asset, start_date, end_date, flag)
    写到独立路径 parquet/st_intervals_ftshare/data.parquet，
    load_st_intervals 优先读该路径，下游 filter_universe 无需改动。

用法：
    python scripts/fetch_st_from_ftshare.py --dry-run     # 只对比不覆盖
    python scripts/fetch_st_from_ftshare.py               # 重建并覆盖
"""
import argparse
import json
import sys
import time
from datetime import date, datetime
from pathlib import Path
from typing import Optional

import polars as pl

_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from quant_swarm.core.data.ftshare_source import (  # noqa: E402
    FTShareDataSource,
)
from quant_swarm.core.data.cninfo_source import (  # noqa: E402
    classify_title,
)
from quant_swarm.core.event_log import SqliteEventLog  # noqa: E402

BATCH = 50
# 独立路径：旧的巨潮重拉任务仍在后台运行，避免它完成后覆盖本表。
OUT = Path(r"D:\quant_data\parquet\st_intervals_ftshare\data.parquet")
RAW = Path(r"D:\quant_data\raw\st_ftshare")
EVENTS_DB = Path(r"D:\quant_data\events\fetch_st_ftshare_events.db")


def to_date(v) -> Optional[date]:
    if v is None or v == "":
        return None
    if isinstance(v, date):
        return v
    s = str(v).strip()
    if len(s) == 8 and s.isdigit():
        return datetime.strptime(s, "%Y%m%d").date()
    return None


def fetch(symbol: str, source: FTShareDataSource, retries: int = 8) -> list:
    """单批拉取，429 时退避重试。"""
    for attempt in range(retries):
        sid, resp = source._rpc({
            "jsonrpc": "2.0", "id": 20,
            "method": "tools/call",
            "params": {
                "name": "ft_v1_stock_st_history",
                "arguments": {"symbol": symbol},
            },
        })
        content = resp.get("result", {}).get("content", [])
        txt = content[0].get("text", "{}") if content else "{}"
        try:
            payload = json.loads(txt)
        except json.JSONDecodeError:
            payload = {"raw": txt[:200]}
        if "error" in payload:
            delay = min(2 ** attempt, 8)
            if attempt == retries - 1:
                raise RuntimeError(f"{symbol[:40]}: {payload['error']}")
            time.sleep(delay)
            continue
        data = payload.get("data", payload)
        return data if isinstance(data, list) else []
    return []


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int, default=None)
    args = ap.parse_args()

    base = pl.scan_parquet(r"D:\quant_data\parquet\market_daily_full\date=*\*.parquet")
    codes = sorted(base.select("asset").unique().collect()["asset"].to_list())
    if args.limit:
        codes = codes[:args.limit]

    EVENTS_DB.parent.mkdir(parents=True, exist_ok=True)
    source = FTShareDataSource(event_log=SqliteEventLog(str(EVENTS_DB)))
    source._ensure_session()

    RAW.mkdir(parents=True, exist_ok=True)
    batches = [codes[i:i + BATCH] for i in range(0, len(codes), BATCH)]
    rows: list[dict] = []
    for i, batch in enumerate(batches):
        try:
            data = fetch(",".join(batch), source)
        except Exception as exc:
            print(f"[{i+1}/{len(batches)}] 失败 {str(exc)[:100]}")
            continue
        for rec in data:
            asset = rec.get("symbol")
            start = to_date(rec.get("start_date"))
            end = to_date(rec.get("end_date"))
            if not asset or start is None:
                continue
            # delist_end=True 表示区间延续至今，用 None 表示 open-ended
            # 与 cninfo_source 的 end_date=null 语义一致
            if rec.get("delist_end"):
                end = None
            if end is not None and end < start:
                continue
            rows.append({
                "asset": asset,
                "start_date": start,
                "end_date": end,
                "flag": rec.get("st_type") or "ST",
                "publish_date": to_date(rec.get("publish_date")),
                "reason": (rec.get("reason") or "")[:200],
            })
        if (i + 1) % 20 == 0 or i == len(batches) - 1:
            print(f"[{i+1}/{len(batches)}] 累计 {len(rows)} 段", flush=True)
        time.sleep(0.4)  # 限流：QPS 上限较低，保守串行

    if not rows:
        print("无数据，不覆盖")
        return 1

    df = (
        pl.DataFrame(rows)
        .sort(["asset", "start_date"])
        .unique(subset=["asset", "start_date", "end_date"], keep="last")
    )
    n_assets = df["asset"].n_unique()
    open_ended = df["end_date"].is_null().sum()
    print(f"重建 {df.height} 段 / {n_assets} 只 / open-ended {open_ended}")

    # 与旧表对比（仅 dry-run 时输出）
    if OUT.exists():
        old = pl.read_parquet(OUT)
        print(f"旧表 {old.height} 段 / {old['asset'].n_unique()} 只")

    if args.dry_run:
        print(df.head(10))
        return 0

    # 下游 filter_universe 只认 4 列，多列会造成 schema 不一致
    slim = df.select(["asset", "start_date", "end_date",
                      pl.col("flag").alias("flag")])
    OUT.parent.mkdir(parents=True, exist_ok=True)
    slim.write_parquet(OUT)
    df.write_parquet(RAW / "st_history_full.parquet")
    print(f"覆盖 -> {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
