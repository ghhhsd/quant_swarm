"""NeoData 资金流补拉编排器（2019-07 ~ 2023-12 历史缺口）。

背景：
- FTShare 资金流仅覆盖 2024-01-02 起（707 交易日）。
- NeoData `fund_flow` 实测历史起点约 2019-07，可补 2019-07-01 ~ 2023-12-31 的缺口。
- NeoData 是 streamable-http MCP（鉴权由 WorkBuddy 会话注入），脚本无法直连；
  因此本脚本只做「编排 + 落盘 + 断点续传」，实际数据由对话中调用
  mcp__neodata__fund_flow 获得后通过 `--feed` 喂回。

约束（来自 NeoData SKILL.md）：
- codes 最多 10 个，逗号分隔不含空格，格式「主体代码.市场后缀」(.SH/.SZ)，不支持北交所 .BJ。
- limit 1-100，按交易日从新到旧取前 N 条。
- 返回字段：trading_date / main_net_inflow（主力净流入，元）/ retail_net_inflow /
  super_large_net_inflow / large_net_inflow 等，与 FTShare main_net_inflow 口径一致（元）。

用法：
1) 生成任务清单：  python scripts/fetch_neodata_flow.py --gen
2) 查看下一个待办：python scripts/fetch_neodata_flow.py --next
3) 喂回一批结果：  python scripts/fetch_neodata_flow.py --feed <result.json>
   （result.json 是 mcp__neodata__fund_flow 的原始返回，含 code/name/data 结构）
4) 合并入表：      python scripts/fetch_neodata_flow.py --finalize
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import polars as pl

RAW = Path("D:/quant_data/raw/neodata_flow")
STATE = RAW / "state.json"
SHARD_DIR = RAW / "shards"
OUT = Path("D:/quant_data/parquet/flow_full")

# 缺口区间（NeoData 起点 ~ FTShare 起点前一天）
START = "20190701"
END = "20231231"
BATCH_SIZE = 10          # 每批代码数（NeoData 上限 10）
DAYS_PER_CALL = 100      # 每次调用的交易日数（limit 上限 100）
STEP_DAYS = 140          # 每窗口日历天数（全区间 12 窗，每窗 69~95 交易日，均 ≤ limit=100）


def load_universe() -> list[str]:
    """全市场沪深标的（排除北交所 .BJ，NeoData 不支持）。"""
    lf = pl.scan_parquet("D:/quant_data/parquet/market_daily_full/date=*/*.parquet")
    assets = lf.select("asset").unique().collect()["asset"].to_list()
    return sorted(a for a in assets if a.split(".")[1] in ("SH", "SZ"))


def build_windows() -> list[tuple[str, str]]:
    """把 2019-07-01 ~ 2023-12-31 切成 STEP_DAYS 的日历区间。"""
    from datetime import date, timedelta

    d0 = date(2019, 7, 1)
    d1 = date(2023, 12, 31)
    windows = []
    cur = d0
    while cur <= d1:
        nxt = min(cur + timedelta(days=STEP_DAYS - 1), d1)
        windows.append((cur.strftime("%Y%m%d"), nxt.strftime("%Y%m%d")))
        cur = nxt + timedelta(days=1)
    return windows


def gen_tasks() -> None:
    """生成待办任务清单（持久化），支持断点续传。"""
    RAW.mkdir(parents=True, exist_ok=True)
    SHARD_DIR.mkdir(parents=True, exist_ok=True)

    universe = load_universe()
    windows = build_windows()

    # 已完成的（从 state 读）
    done = set()
    if STATE.exists():
        st = json.loads(STATE.read_text(encoding="utf-8"))
        for t in st.get("done", []):
            done.add((t[0], t[1], tuple(t[2])))

    tasks = []
    for w in windows:
        # 每个窗口按 BATCH_SIZE 分组
        for i in range(0, len(universe), BATCH_SIZE):
            batch = universe[i:i + BATCH_SIZE]
            key = (w[0], w[1], "\n".join(batch))
            if (w[0], w[1], tuple(batch)) in done:
                continue
            tasks.append({"start": w[0], "end": w[1], "codes": batch})

    state = {
        "total": len(tasks),
        "done_count": len(done),
        "pending_count": len(tasks),
        "windows": len(windows),
        "universe_size": len(universe),
        "done": [[t[0], t[1], list(t[2])] for t in done],
    }
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"任务清单已生成：{len(tasks)} 待办（已完成 {len(done)}）")
    print(f"  全市场沪深 {len(universe)} 只 × {len(windows)} 窗口 = "
          f"{len(universe) // BATCH_SIZE * len(windows)} 批")


def next_task() -> dict | None:
    """返回下一个待办任务（含 codes 和 start/end）。"""
    if not STATE.exists():
        print("请先 --gen", file=sys.stderr)
        return None
    st = json.loads(STATE.read_text(encoding="utf-8"))
    done = {(t[0], t[1], tuple(t[2])) for t in st.get("done", [])}
    windows = build_windows()
    universe = load_universe()
    for w in windows:
        for i in range(0, len(universe), BATCH_SIZE):
            batch = universe[i:i + BATCH_SIZE]
            if (w[0], w[1], tuple(batch)) in done:
                continue
            return {"start": w[0], "end": w[1], "codes": batch}
    return None


def feed_result(result_path: str) -> None:
    """喂回一批 MCP 结果，落盘分片并标记完成。

    result_path 指向 mcp__neodata__fund_flow 的原始返回 JSON。
    返回结构：[{code, name, data:[{trading_date, main_net_inflow, ...}]}]
    """
    data = json.loads(Path(result_path).read_text(encoding="utf-8"))
    # 兼容三种返回：直接 list / {"result": [...]} / {"status", "metadata", "result": [...]}
    if isinstance(data, list):
        arr = data
    elif isinstance(data, dict):
        arr = data.get("result", data.get("data", []))
        if not isinstance(arr, list):
            arr = []
    else:
        arr = []

    rows = []
    for item in arr:
        code = item.get("code")
        if not code:
            continue
        for rec in item.get("data", []):
            rows.append({
                "asset": code,
                "date": rec.get("trading_date"),
                "main_net_inflow": rec.get("main_net_inflow"),
                "retail_net_inflow": rec.get("retail_net_inflow"),
                "super_large_net_inflow": rec.get("super_large_net_inflow"),
                "large_net_inflow": rec.get("large_net_inflow"),
                "source": "neodata",
            })

    if not rows:
        print("警告：无数据行，跳过", file=sys.stderr)
        return

    df = pl.DataFrame(rows, schema={
        "asset": pl.Utf8, "date": pl.Utf8,
        "main_net_inflow": pl.Float64, "retail_net_inflow": pl.Float64,
        "super_large_net_inflow": pl.Float64, "large_net_inflow": pl.Float64,
        "source": pl.Utf8,
    })
    # 落盘：按 asset 分片
    for asset in df["asset"].unique().to_list():
        sub = df.filter(pl.col("asset") == asset)
        out = SHARD_DIR / f"{asset}.parquet"
        if out.exists():
            old = pl.read_parquet(out)
            sub = pl.concat([old, sub]).unique(subset=["asset", "date"], keep="last")
        sub.write_parquet(out)

    # 标记完成（需要知道这批对应哪个任务 —— 从 codes 反推）
    codes_in_batch = sorted(df["asset"].unique().to_list())
    st = json.loads(STATE.read_text(encoding="utf-8"))
    # 简化：按 start/end 无法精确反推，这里按「这批 codes 在最近一个窗口内全拉齐」判断
    # 实际标记由调用方显式传 --mark
    print(f"已落盘 {df.height} 行 / {len(codes_in_batch)} 只标的")


def mark_done(codes: list[str], start: str, end: str) -> None:
    """显式标记一个任务完成。"""
    st = json.loads(STATE.read_text(encoding="utf-8"))
    key = (start, end, tuple(codes))
    done = {(t[0], t[1], tuple(t[2])) for t in st.get("done", [])}
    done.add(key)
    st["done"] = [[t[0], t[1], list(t[2])] for t in done]
    st["done_count"] = len(done)
    st["pending_count"] = max(0, st.get("total", 0) - len(done))
    STATE.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已标记完成：{start}~{end} {len(codes)} 只，累计完成 {len(done)}")


MERGE_COLS = ["asset", "date", "main_net_inflow", "retail_net_inflow",
              "super_large_net_inflow", "large_net_inflow", "source"]


def normalize_flow_date(df: pl.DataFrame) -> pl.DataFrame:
    """把 date 列归一化为单一 `YYYY-MM-DD` 字符串格式。

    兼容 NeoData 分片的 `YYYYMMDD`、FTShare 的 `YYYY-MM-DD` 及 pl.Date，
    避免两段混存导致 (asset,date) 去重键失配（重叠日 FTShare 优先失效）。
    """
    if "date" not in df.columns:
        return df
    raw = pl.col("date").cast(pl.Utf8).str.replace_all("-", "")
    canonical = (raw.str.slice(0, 4) + "-" + raw.str.slice(4, 2) + "-" + raw.str.slice(6, 2))
    expr = pl.when(raw.str.len_chars() == 8).then(canonical).otherwise(raw)
    return df.with_columns(expr.alias("date"))


def merge_flow_frames(nd: pl.DataFrame | None, ft: pl.DataFrame | None) -> pl.DataFrame:
    """合并 NeoData 分片与 FTShare 资金流；重叠日以 FTShare 优先。

    两路 date 先归一化为 YYYY-MM-DD，再去重（subset asset+date, keep last），
    确保跨格式同日被识别为同一键。
    """
    if nd is not None and "source" not in nd.columns:
        nd = nd.with_columns(pl.lit("neodata").alias("source"))
    if nd is not None:
        nd = normalize_flow_date(nd.select(MERGE_COLS))
    if ft is not None:
        ft = ft.with_columns(pl.lit("ftshare").alias("source"))
        ft = ft.select(["asset", "date", "main_net_inflow", "source"]).with_columns([
            pl.lit(None, dtype=pl.Float64).alias("retail_net_inflow"),
            pl.lit(None, dtype=pl.Float64).alias("super_large_net_inflow"),
            pl.lit(None, dtype=pl.Float64).alias("large_net_inflow"),
        ]).select(MERGE_COLS)
        ft = normalize_flow_date(ft)

    if nd is not None and ft is not None:
        return pl.concat([nd, ft]).unique(subset=["asset", "date"], keep="last")
    if nd is not None:
        return nd
    if ft is not None:
        return ft
    raise ValueError("merge_flow_frames: nd 与 ft 均为空")


def finalize() -> None:
    """合并分片 + FTShare 资金流 → flow_full。"""
    import glob

    # 1) NeoData 分片
    nd_files = glob.glob(str(SHARD_DIR / "*.parquet"))
    nd = pl.concat([pl.read_parquet(f) for f in nd_files]) if nd_files else None

    # 2) FTShare 资金流
    ft_files = glob.glob("D:/quant_data/raw/ftshare_all_flow/*.parquet")
    ft = pl.concat([pl.read_parquet(f) for f in ft_files]) if ft_files else None

    merged = merge_flow_frames(nd, ft)

    OUT.mkdir(parents=True, exist_ok=True)
    merged.sort(["asset", "date"]).write_parquet(OUT / "data.parquet")
    print(f"flow_full 合并完成：{merged.height} 行 / {merged['asset'].n_unique()} 只")
    print(f"  时间范围 {merged['date'].min()} ~ {merged['date'].max()}")
    g = merged.with_columns(pl.col("date").str.slice(0, 4).alias("y")).group_by("y").agg(
        pl.len().alias("n"),
        (pl.col("main_net_inflow").is_not_null().sum() / pl.len()).alias("cov"),
    ).sort("y")
    print(g)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gen", action="store_true", help="生成任务清单")
    ap.add_argument("--next", action="store_true", help="查看下一个待办任务")
    ap.add_argument("--feed", type=str, help="喂回一批 MCP 结果 JSON")
    ap.add_argument("--mark", type=str, help="标记完成，格式 start,end,code1|code2|...")
    ap.add_argument("--finalize", action="store_true", help="合并入 flow_full")
    args = ap.parse_args()

    if args.gen:
        gen_tasks()
    elif args.next:
        t = next_task()
        if t:
            print(json.dumps({"start": t["start"], "end": t["end"],
                              "codes": ",".join(t["codes"])}, ensure_ascii=False))
        else:
            print("ALL_DONE")
    elif args.feed:
        feed_result(args.feed)
    elif args.mark:
        parts = args.mark.split(",", 2)
        start, end, codes = parts[0], parts[1], parts[2].split("|")
        mark_done(codes, start, end)
    elif args.finalize:
        finalize()
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
