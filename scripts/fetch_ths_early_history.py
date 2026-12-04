"""
同花顺历史 K 线批量回补（v6.24）：补 2010-01-01 至 2016-12-31 的不复权日线。

为什么需要：
    dump 的 daily-k 是滚动 10 年窗口（当前 2016-12-05 起），
    2014-12~2016-12 两年缺口无法从 dump 取得。
    官方文档 `/api/a-share/prices/historical-batch` 支持：
    - 单次 10 个代码
    - 任意 10 自然年窗口
    - adjust=none / forward / backward
    不限累计调用次数（https://fuyao.aicubes.cn/llms-full.txt「调用频率与限流」）。

口径选择 adjust=none：
    本项目的后复权由自研 core/data/adjust.py 基于同花顺全历史复权因子事件生成，
    直接取上游 backward 会引入第二套复权口径，和 market_daily 的价格水平不一致。
    因此这里只取原始价，后续统一用 build_factors 重建。

用法：
    THS_KEY=xxx python scripts/fetch_ths_early_history.py --start 2010-01-01 --end 2016-12-31
    THS_KEY=xxx python scripts/fetch_ths_early_history.py --resume
"""
import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import polars as pl

_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

# 同花顺 date_ms 是 Asia/Shanghai 零点 = UTC 前一日 16:00，
# 直接整除 86400000 会整体早一天（build_market_daily.py 已踩过这个坑）。
CST_OFFSET_MS = 8 * 3600 * 1000

BASE = "https://fuyao.aicubes.cn/api/a-share/prices/historical-batch"
RAW_DIR = Path(r"D:\quant_data\raw\ths_early_history")
CODES_FILE = Path(r"D:\quant_data\universe_all.txt")
BATCH = 10
CHECKPOINT = 50

BAR_SCHEMA = {
    "asset": pl.Utf8, "date": pl.Date,
    "open": pl.Float64, "high": pl.Float64, "low": pl.Float64,
    "close": pl.Float64, "volume": pl.Float64, "amount": pl.Float64,
}


def ms(date_str: str) -> int:
    """日期字符串 → Asia/Shanghai 零点毫秒时间戳（显式时区，不依赖机器本地时区）。"""
    dt = datetime.fromisoformat(date_str).replace(
        tzinfo=timezone(timedelta(hours=8)))
    return int(dt.timestamp() * 1000)


def fetch_batch(codes: list[str], start_ms: int, end_ms: int,
                key: str, timeout: int = 60) -> pl.DataFrame:
    q = urllib.parse.urlencode({
        "thscodes": ",".join(codes), "interval": "1d",
        "start": start_ms, "end": end_ms, "adjust": "none",
    })
    req = urllib.request.Request(BASE + "?" + q, headers={"X-api-key": key})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    if payload.get("code") != 0:
        raise RuntimeError(f"code={payload.get('code')} {payload.get('message')}")

    rows = []
    for group in payload.get("data", {}).get("item", []):
        asset = group.get("thscode")
        for bar in group.get("item", []):
            # date_ms 是 Asia/Shanghai 零点 → 加 8h 再取 UTC 日期
            d = ((int(bar["date_ms"]) + CST_OFFSET_MS) // 86_400_000)
            rows.append({
                "asset": asset,
                "date": datetime.fromtimestamp(
                    d * 86_400, tz=timezone.utc).date(),
                "open": bar.get("open_price"), "high": bar.get("high_price"),
                "low": bar.get("low_price"), "close": bar.get("close_price"),
                "volume": bar.get("volume"), "amount": bar.get("turnover"),
            })
    return pl.DataFrame(rows, schema=BAR_SCHEMA)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2010-01-01")
    ap.add_argument("--end", default="2016-12-31")
    ap.add_argument("--key-env", default="THS_KEY", help="API key 环境变量名")
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 批（冒烟测试）")
    args = ap.parse_args()

    import os
    key = os.environ.get(args.key_env)
    if not key:
        print(f"[error] 环境变量 {args.key_env} 未设置")
        return 2

    codes = [c.strip() for c in CODES_FILE.read_text(encoding="utf-8").splitlines()
             if c.strip()]
    batches = [codes[i:i + BATCH] for i in range(0, len(codes), BATCH)]
    if args.limit:
        batches = batches[:args.limit]

    RAW_DIR.mkdir(parents=True, exist_ok=True)
    done = set()
    if args.resume:
        done = {p.stem for p in RAW_DIR.glob("part_*.parquet")}
        print(f"[resume] 已完成 {len(done)} 批")

    start_ms, end_ms = ms(args.start), ms(args.end)
    print(f"[in] {len(codes)} 只 / {len(batches)} 批 / {args.start}~{args.end}")
    print(f"[time] start_ms={start_ms} end_ms={end_ms}")

    failed: list[str] = []
    total_bars = 0
    pending: list[pl.DataFrame] = []

    for i, batch in enumerate(batches):
        name = f"part_{i:04d}"
        if name in done:
            continue
        for attempt in range(2):
            try:
                df = fetch_batch(batch, start_ms, end_ms, key)
                break
            except Exception as exc:  # noqa: BLE001 - 网络错误分类记录
                if attempt == 1:
                    failed.append(",".join(batch))
                    print(f"[{i+1}/{len(batches)}] FAILED {exc}")
                else:
                    time.sleep(2)
        else:
            continue

        total_bars += df.height
        pending.append(df)
        if len(pending) >= CHECKPOINT or i == len(batches) - 1:
            out = pl.concat(pending)
            out.write_parquet(RAW_DIR / f"{name}.parquet")
            pending = []
            print(f"[{i+1}/{len(batches)}] checkpoint -> {name} "
                  f"累计 {total_bars} 根")
        time.sleep(0.3)

    manifest = {
        "start": args.start, "end": args.end,
        "codes": len(codes), "batches": len(batches),
        "bars": total_bars, "failed": failed,
    }
    (RAW_DIR / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[done] {total_bars} 根K线 / 失败 {len(failed)} 批 -> {RAW_DIR}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
