"""拉取并落盘 A 股 ST / 退市风险警示区间（v6.24）。

输出：
    D:\\quant_data\\raw\\st_cninfo\\{date}\\announcements.parquet   原始公告（可审计）
    D:\\quant_data\\parquet\\st_intervals\\data.parquet             区间表
    D:\\quant_data\\parquet\\st_intervals\\manifest.json

区间表契约：asset / start_date / end_date / flag
    end_date 为 None 表示「区间至今仍 ST」。

用法：
    python scripts/fetch_st_intervals.py --codes universe_100    # 读 D:\\quant_data\\universe_100.txt
    python scripts/fetch_st_intervals.py --codes 000898,002157,600519
    python scripts/fetch_st_intervals.py --codes universe_100 --resume   # 断点续跑

耗时参考：单只约 0.35 s（含限速），100 只约 35 秒，全市场 5,583 只约 33 分钟。
全量建议低峰期跑，且失败不重试（宁缺毋滥，failed 会写进 manifest 供补跑）。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

import polars as pl

_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from quant_swarm.core.data.cninfo_source import (  # noqa: E402
    CninfoSource, build_st_intervals, parse_st_events,
)

RAW_ROOT = Path(r"D:\quant_data\raw\st_cninfo")
OUT_DIR = Path(r"D:\quant_data\parquet\st_intervals")
UNIVERSE_DIR = Path(r"D:\quant_data")


def load_codes(spec: str) -> list[str]:
    """支持三种写法：逗号分隔代码 / universe_100 之类的文件名 / 纯代码前缀。"""
    s = spec.strip()
    if "," in s:
        return [c.strip() for c in s.split(",") if c.strip()]
    p = UNIVERSE_DIR / (s if s.endswith(".txt") else f"{s}.txt")
    if p.exists():
        text = p.read_text(encoding="utf-8").strip()
        return [c.strip() for c in text.replace("\n", ",").split(",") if c.strip()]
    return [s]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="拉取 ST / 退市风险警示区间")
    ap.add_argument("--codes", required=True, help="universe_100 / 000898,002157 / 单只代码")
    ap.add_argument("--interval", type=float, default=0.35, help="请求间隔秒")
    ap.add_argument("--resume", action="store_true", help="复用已落盘的原始公告")
    args = ap.parse_args(argv)

    codes = load_codes(args.codes)
    print(f"[in] {len(codes)} 只标的")

    snap = dt.date.today().isoformat()
    raw_dir = RAW_ROOT / snap
    raw_dir.mkdir(parents=True, exist_ok=True)
    raw_file = raw_dir / "announcements.parquet"

    if args.resume and raw_file.exists():
        ann = pl.read_parquet(raw_file)
        print(f"[resume] 复用 {raw_file}（{ann.height} 条）")
        stats = {"resumed": True}
    else:
        src = CninfoSource(request_interval=args.interval)
        ann, st = src.fetch_st_announcements(codes)
        stats = {"requested": st.requested, "succeeded": st.succeeded,
                 "empty": st.empty, "failed": st.failed, "errors": st.errors[:50]}
        print(f"[fetch] ok={st.succeeded} empty={st.empty} failed={st.failed} "
              f"公告 {ann.height} 条")
        if st.errors:
            print(f"[fetch] 前 3 条错误: {st.errors[:3]}")
        ann.write_parquet(raw_file)
        print(f"[raw] -> {raw_file}")

    events = parse_st_events(ann)
    intervals = build_st_intervals(events)
    print(f"[parse] 状态事件 {events.height} 条 → 区间 {intervals.height} 条")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUT_DIR / "data.parquet"
    intervals.write_parquet(out)

    hit_assets = intervals["asset"].n_unique() if intervals.height else 0
    manifest = {
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "codes_requested": len(codes),
        "assets_with_st": hit_assets,
        "hit_ratio": round(hit_assets / max(len(codes), 1) * 100, 2),
        "intervals": intervals.height,
        "raw": str(raw_file),
        "out": str(out),
        **stats,
    }
    (OUT_DIR / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"[out] {out}")
    print(f"[stat] 曾 ST 标的 {hit_assets}/{len(codes)} = {manifest['hit_ratio']}%")
    if intervals.height:
        print(intervals.head(8))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
