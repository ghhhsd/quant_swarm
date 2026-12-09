#!/usr/bin/env python
"""全市场财务三指标拉取（同花顺 indicators，披露当时口径，已对拍 14/14）。

字段映射（原值百分数 -> 小数）：
  index_weighted_avg_roe                  -> roe
  sale_gross_margin                       -> gross_margin
  calculate_operating_income_yoy_growth_ratio -> yoy_revenue_growth

单只单期，12 并发约 0.043s/次，全市场 2011Q4 起 ~34 万次 ≈ 4.5h。
按 asset 分片落盘，支持断点续传（重跑跳过已完成标的）。
"""
from __future__ import annotations

import argparse
import json
import random
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import polars as pl

BASE = "https://fuyao.aicubes.cn/api/a-share/financials/indicators"
RAW = Path("D:/quant_data/raw/ths_financials")

# 服务端 X-RateLimit-Limit=15（每秒令牌桶）。并发 4 时单次请求约 40~60ms，
# 不加节流会瞬间打出 ~60+ QPS 并收到 code=4001 rate_limited。
# 全局按 0.08s/次（12.5 QPS）放行，留余量给同 key 的其它调用。
_THROTTLE_LOCK = threading.Lock()
_MIN_INTERVAL = 0.08
_next_at = 0.0


def throttle() -> None:
    global _next_at
    with _THROTTLE_LOCK:
        now = time.monotonic()
        if _next_at > now:
            time.sleep(_next_at - now)
            now = time.monotonic()
        _next_at = max(now, _next_at) + _MIN_INTERVAL


class RateLimited(Exception):
    """业务信封 code=4001 / daily_limited：本日配额耗尽，需停止而非写空值。"""
MAP = {
    "index_weighted_avg_roe": "roe",
    "sale_gross_margin": "gross_margin",
    "calculate_operating_income_yoy_growth_ratio": "yoy_revenue_growth",
}


def load_key() -> str:
    for p in (Path(".env"), Path("D:/quant_data/.env")):
        if p.exists():
            for line in p.read_text(encoding="utf-8").splitlines():
                if line.startswith(("THS_KEY=", "FUYAO_APIKEY=")):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise RuntimeError("THS_KEY not found")


def period_ends(start_year: int) -> list[tuple[str, int, int]]:
    """同花顺 2011Q4 起可用；返回 (period_end, year, quarter)。"""
    out = []
    for y in range(start_year, 2027):
        for q, md in ((1, "03-31"), (2, "06-30"), (3, "09-30"), (4, "12-31")):
            pe = f"{y}-{md}"
            if pe > "2026-09-30":
                continue
            if y == 2011 and q < 4:
                continue
            out.append((pe, y, q))
    return out


def fetch_one_asset(asset: str, periods: list[tuple[str, int, int]], key: str,
                    retries: int = 4) -> list[dict]:
    rows = []
    for pe, y, q in periods:
        url = f"{BASE}?thscode={asset}&report={y}-{q}"
        req = urllib.request.Request(url, headers={"X-api-key": key})
        ok = False
        for attempt in range(retries):
            try:
                throttle()
                r = json.load(urllib.request.urlopen(req, timeout=25))
                # 关键：HTTP 200 也可能返回业务错误信封。必须检查 code，
                # 否则 code=4001 daily_limited 会被当成成功写入 null 行（污染）。
                code = r.get("code")
                if code != 0:
                    msg = str(r.get("message", ""))
                    if code == 4001 or "limit" in msg.lower() or "quota" in msg.lower():
                        raise RateLimited(f"code={code} {msg[:80]}")
                    break  # 其它业务错误（如 3001 无数据）跳过该期
                inds = {}
                data = r.get("data")
                if isinstance(data, dict):
                    for ab in data.get("abilities", []):
                        for it in ab.get("indicators", []):
                            inds[it.get("index_id")] = it.get("value")
                rec = {"asset": asset, "report_date": pe}
                for src, dst in MAP.items():
                    v = inds.get(src)
                    try:
                        rec[dst] = None if v in (None, "") else float(v) / 100.0
                    except (TypeError, ValueError):
                        rec[dst] = None
                # 只保留至少有一个非空字段的行，杜绝全 null 空壳
                if any(rec[c] is not None for c in MAP.values()):
                    rows.append(rec)
                ok = True
                break
            except RateLimited:
                raise  # 日配额耗尽，交由主循环优雅停止，不写空文件
            except urllib.error.HTTPError as e:
                if e.code in (429, 500, 502, 503, 504) and attempt < retries - 1:
                    time.sleep(min(4.0, 0.5 * (2 ** attempt)) + random.random() * 0.3)
                    continue
                break  # 404 = 该期无数据，跳过
            except Exception:
                if attempt < retries - 1:
                    time.sleep(min(4.0, 0.5 * (2 ** attempt)) + random.random() * 0.3)
                    continue
                break
        if not ok:
            continue
    return rows


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start-year", type=int, default=2011)
    ap.add_argument("--workers", type=int, default=12)
    ap.add_argument("--limit", type=int, default=0, help="调试：只处理前 N 只")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    key = load_key()
    RAW.mkdir(parents=True, exist_ok=True)

    lf = pl.scan_parquet("D:/quant_data/parquet/market_daily_full/date=*/*.parquet")
    meta = lf.group_by("asset").agg(pl.col("date").min().alias("first_date")).collect()
    periods = period_ends(args.start_year)
    print(f"periods={len(periods)} ({periods[0][0]} .. {periods[-1][0]})", flush=True)

    tasks = []
    for row in meta.iter_rows(named=True):
        asset = row["asset"]
        out = RAW / f"asset={asset}.parquet"
        if out.exists() and not args.force:
            # 旧版本把限流响应当成功，写出「有行但三字段全 null」空壳；必须重拉
            old = pl.read_parquet(out)
            if old.height > 0 and any(old[c].is_not_null().any() for c in MAP.values()):
                continue
        first = row["first_date"]
        # 上市前的报告期不请求
        ps = [p for p in periods if p[0] >= str(first)]
        if ps:
            tasks.append((asset, ps))
    tasks.sort(key=lambda x: x[0])
    if args.limit:
        tasks = tasks[:args.limit]
    print(f"pending assets={len(tasks)} "
          f"est_requests={sum(len(p) for _, p in tasks)}", flush=True)

    t0 = time.time()
    done = empty = failed = 0
    rate_limited = False
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(fetch_one_asset, a, p, key): a for a, p in tasks}
        for i, fut in enumerate(as_completed(futs), 1):
            asset = futs[fut]
            try:
                rows = fut.result()
                out = RAW / f"asset={asset}.parquet"
                if rows:
                    pl.DataFrame(rows, schema={
                        "asset": pl.Utf8, "report_date": pl.Utf8,
                        "roe": pl.Float64, "gross_margin": pl.Float64,
                        "yoy_revenue_growth": pl.Float64,
                    }).write_parquet(out)
                    done += 1
                else:
                    empty += 1
            except RateLimited as e:
                # 日配额耗尽：停止写盘，取消未完成任务（它们也会限流）。
                # 已成功落盘的分片保留，次日重跑会自动跳过。
                if not rate_limited:
                    print(f"RATE_LIMITED at {i}/{len(tasks)}: {e}", flush=True)
                    rate_limited = True
                for f in futs:
                    f.cancel()
                failed += 1
            except Exception as e:
                failed += 1
                if failed <= 8:
                    print(f"FAIL {asset}: {type(e).__name__}: {str(e)[:120]}", flush=True)
            if i % 500 == 0:
                el = time.time() - t0
                print(f"progress={i}/{len(tasks)} done={done} empty={empty} "
                      f"failed={failed} elapsed={el:.0f}s "
                      f"eta={el / i * (len(tasks) - i) / 60:.0f}min", flush=True)

    # 合并分片（只合并至少一个财务字段非空的文件）
    files = []
    for f in sorted(RAW.glob("asset=*.parquet")):
        d = pl.read_parquet(f)
        if d.height > 0 and any(d[c].is_not_null().any() for c in MAP.values()):
            files.append(f)
    if files:
        pl.concat([pl.read_parquet(f) for f in files]).write_parquet(RAW / "data.parquet")
    print(f"DONE assets={done} empty={empty} failed={failed} "
          f"files={len(files)} elapsed={(time.time() - t0) / 60:.1f}min")


if __name__ == "__main__":
    main()
