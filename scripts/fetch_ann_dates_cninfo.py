#!/usr/bin/env python
"""用巨潮免费公告接口拉全市场财报真实披露日（PIT 生效日）。

官方源、不限累计调用（披露日当前已由 efinance 覆盖 2016+，本脚本保留用于补 2016 前）。
按四类财报公告查询：category_ndbg/bndbg/yjdbg/sjdbg_szsh，
从公告标题解析出报告期（年+季度），announcementTime 即真实披露日。

输出 raw/ann_dates_cninfo/data.parquet: asset, report_date, announce_date, source
支持断点续传：逐只落盘 asset=XXX.parquet，重跑跳过。
"""
from __future__ import annotations

import argparse
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

import polars as pl

URL = "http://www.cninfo.com.cn/new/hisAnnouncement/query"
RAW = Path("D:/quant_data/raw/ann_dates_cninfo")
CATS = {
    "Q1": "category_yjdbg_szsh",
    "Q2": "category_bndbg_szsh",
    "Q3": "category_sjdbg_szsh",
    "Q4": "category_ndbg_szsh",
}
# 标题中的年份与期次，如 "2025年第一季度报告" / "2024年年度报告"
YEAR_RE = re.compile(r"(20\d{2})\s*年")


def orgid_for(code: str) -> str:
    """巨潮 orgId 通常是 gssh+代码（沪）/ gssz+代码（深），需从本地映射读。"""
    return _ORGIDS.get(code, "")


def load_orgids() -> dict[str, str]:
    import sys
    root = Path(__file__).resolve().parents[1] / "src"
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from quant_swarm.core.data.cninfo_source import CninfoSource
    return CninfoSource(request_interval=0.0).load_orgids()


_ORGIDS: dict[str, str] = {}


def parse_period(title: str, q: str) -> str | None:
    """从标题解析报告期末日。标题年份即报告年度（年报/中报/季报均如此）。"""
    m = YEAR_RE.search(title)
    if not m:
        return None
    y = int(m.group(1))
    if not (2010 <= y <= 2026):
        return None
    return {
        "Q1": f"{y}-03-31", "Q2": f"{y}-06-30",
        "Q3": f"{y}-09-30", "Q4": f"{y}-12-31",
    }[q]


def to_asset(code: str) -> str:
    if code.startswith(("6", "9")):
        return f"{code}.SH"
    if code.startswith(("4", "8")):
        return f"{code}.BJ"
    return f"{code}.SZ"


class RateLimited(Exception):
    """巨潮反爬/封禁（HTTP 403/429 或响应为空/异常）。"""


def query(code: str, orgid: str, category: str, retries: int = 3) -> list[dict]:
    payload = {
        "pageNum": 1, "pageSize": 30, "column": "szse", "tabName": "fulltext",
        "plate": "", "stock": f"{code},{orgid}", "searchkey": "", "secid": "",
        "category": category, "trade": "", "seDate": "2010-01-01~2026-12-31",
        "sortName": "", "sortType": "", "isHLtitle": "true",
    }
    data = urllib.parse.urlencode(payload).encode()
    req = urllib.request.Request(
        URL, data=data,
        headers={"User-Agent": "Mozilla/5.0",
                 "Referer": "http://www.cninfo.com.cn/new/commonUrl?url=disclosure/list/notice"})
    for attempt in range(retries):
        try:
            r = json.load(urllib.request.urlopen(req, timeout=25))
            anns = r.get("announcements")
            if anns is None and isinstance(r, dict) and "error" in str(r).lower():
                # 响应异常信封，可能是反爬拦截
                time.sleep(2.0)
                continue
            return anns or []
        except urllib.error.HTTPError as e:
            if e.code in (403, 429):
                raise RateLimited(f"HTTP {e.code}")
            if attempt < retries - 1:
                time.sleep(0.8 * (attempt + 1))
                continue
            return []
        except Exception:
            if attempt < retries - 1:
                time.sleep(0.8 * (attempt + 1))
                continue
            return []
    return []


def fetch_asset(asset: str, interval: float) -> list[dict]:
    code = asset.split(".")[0]
    orgid = orgid_for(code)
    if not orgid:
        return []
    out = []
    for q, cat in CATS.items():
        anns = query(code, orgid, cat)
        for a in anns:
            title = (a.get("announcementTitle") or "").replace("<em>", "").replace("</em>", "")
            # 过滤英文版/摘要/更正等非主报告（保留正文，去重后取最早/最准）
            if any(k in title for k in ("英文", "English", "摘要", "取消", "撤回")):
                continue
            pe = parse_period(title, q)
            ts = a.get("announcementTime")
            if not pe or not ts:
                continue
            ann = datetime.fromtimestamp(ts / 1000).strftime("%Y-%m-%d")
            out.append({"asset": asset, "report_date": pe,
                        "announce_date": ann, "source": "cninfo"})
        time.sleep(interval)
    # 同一 report_date 取最早的公告时间（正文披露日）
    if not out:
        return []
    df = pl.DataFrame(out)
    return (df.group_by(["asset", "report_date"])
            .agg(pl.col("announce_date").min().alias("announce_date"),
                 pl.col("source").first().alias("source"))
            .to_dicts())


def main() -> None:
    global _ORGIDS
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--interval", type=float, default=0.5)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--pre2016-only", action="store_true",
                    help="只保留 report_date <= 2015-12-31 的披露日（efinance 已覆盖 2016+）")
    args = ap.parse_args()

    _ORGIDS = load_orgids()
    RAW.mkdir(parents=True, exist_ok=True)
    print(f"orgids={len(_ORGIDS)}", flush=True)

    lf = pl.scan_parquet("D:/quant_data/parquet/market_daily_full/date=*/*.parquet")
    assets = lf.select(pl.col("asset").unique()).collect()["asset"].to_list()
    tasks = [a for a in assets
             if args.force or not (RAW / f"asset={a}.parquet").exists()
             and a.split(".")[0] in _ORGIDS]
    if args.limit:
        tasks = tasks[:args.limit]
    print(f"pending={len(tasks)} assets, workers={args.workers}, "
          f"interval={args.interval}s", flush=True)

    t0 = time.time()
    done = empty = failed = 0
    stop = False
    try:
        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            futs = {ex.submit(fetch_asset, a, args.interval): a for a in tasks}
            for i, fut in enumerate(as_completed(futs), 1):
                asset = futs[fut]
                try:
                    rows = fut.result()
                    out = RAW / f"asset={asset}.parquet"
                    if rows:
                        if args.pre2016_only:
                            rows = [r for r in rows if r["report_date"] <= "2015-12-31"]
                        if rows:
                            pl.DataFrame(rows, schema={
                                "asset": pl.Utf8, "report_date": pl.Utf8,
                                "announce_date": pl.Utf8, "source": pl.Utf8,
                            }).write_parquet(out)
                            done += 1
                        else:
                            empty += 1
                    else:
                        empty += 1
                except RateLimited as e:
                    print(f"RATE_LIMITED at {asset}: {e}，停止本轮，已落盘成果保留",
                          flush=True)
                    stop = True
                    break
                except Exception as e:
                    failed += 1
                    if failed <= 5:
                        print(f"FAIL {asset}: {type(e).__name__}: {str(e)[:100]}",
                              flush=True)
                if i % 100 == 0:
                    el = time.time() - t0
                    print(f"progress={i}/{len(tasks)} done={done} empty={empty} "
                          f"failed={failed} elapsed={el:.0f}s", flush=True)
    finally:
        files = sorted(RAW.glob("asset=*.parquet"))
        if files:
            pl.concat([pl.read_parquet(f) for f in files]).write_parquet(RAW / "data.parquet")
        print(f"{'STOPPED' if stop else 'DONE'} assets={done} empty={empty} "
              f"failed={failed} files={len(files)} "
              f"elapsed={(time.time() - t0) / 60:.1f}min")


if __name__ == "__main__":
    main()
