"""守候估值重拉任务结束，自动完成全市场深度字段收尾（v6.25）。

用户授权「先想办法处理、不要再问」后无人值守执行：
  1. 等估值日志出现完成标志，且资金流 L1 已落盘
  2. 校验估值缓存非空率（防止再出现全空壳）
  3. resume 补漏（最多 2 轮，只针对仍在失败的标的）
  4. finalize valuation / flow 到 L1
  5. build_fused_all --deep-source ftshare_all --base market_daily_full --out fused_deep
  6. 覆盖率校验

用法：
    .venv/Scripts/python.exe scripts/finalize_deep_pipeline.py
日志：D:/quant_data/deep_pipeline_finalize.log
"""
import subprocess
import sys
import time
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
VENV = ROOT / ".venv" / "Scripts" / "python.exe"
VAL_LOG = Path("D:/quant_data/ftshare_valuation_refetch.log")
OUT_LOG = Path("D:/quant_data/deep_pipeline_finalize.log")
VAL_RAW = Path("D:/quant_data/raw/ftshare_all_valuation")
FLOW_L1 = Path("D:/quant_data/parquet/ftshare_capital_flow_all")
VAL_L1 = Path("D:/quant_data/parquet/ftshare_valuation_all")
DEEP_L1 = Path("D:/quant_data/parquet/fused_deep")
WAIT_TIMEOUT_S = 3 * 3600
POLL_S = 30


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    with OUT_LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def run(script: str, args: list[str], tag: str) -> int:
    log(f"{tag}: START {' '.join(args)}")
    cmd = [str(VENV), str(ROOT / "scripts" / script), *args]
    with OUT_LOG.open("a", encoding="utf-8") as f:
        rc = subprocess.call(cmd, cwd=ROOT, stdout=f, stderr=subprocess.STDOUT)
    log(f"{tag}: EXIT={rc}")
    return rc


def wait_for_valuation() -> bool:
    t0 = time.time()
    while time.time() - t0 < WAIT_TIMEOUT_S:
        if VAL_LOG.exists():
            txt = VAL_LOG.read_text(encoding="utf-8", errors="ignore")
            if "完成：失败" in txt:
                log("估值任务已完成（日志出现完成标志）")
                return True
        time.sleep(POLL_S)
    log("ERROR 等待估值任务超时")
    return False


def wait_for_flow_l1() -> bool:
    t0 = time.time()
    while time.time() - t0 < 1800:
        if FLOW_L1.exists() and any(FLOW_L1.glob("date=*/*.parquet")):
            log("资金流 L1 已落盘")
            return True
        time.sleep(POLL_S)
    log("ERROR 资金流 L1 落盘超时")
    return False


def check_valuation_cache() -> bool:
    files = sorted(VAL_RAW.glob("*.parquet"))
    if not files:
        log("ERROR 估值缓存为空")
        return False
    total = 0
    nz = 0
    for f in files:
        df = pl.read_parquet(f)
        total += df.height
        for c in ("pe_ratio", "pb_ratio", "market_cap"):
            if c in df.columns:
                nz += df[c].null_count()
    ratio = (total - nz / 3) / total if total else 0
    log(f"估值缓存 {len(files)} 文件 / {total} 行 / 空值率 {1 - ratio:.1%}")
    if ratio < 0.3:
        log("ERROR 估值缓存空值率过高，疑似空壳，拒绝 finalize")
        return False
    return True


def main() -> int:
    OUT_LOG.write_text("", encoding="utf-8")
    log("=== 全市场深度字段收尾守候启动 ===")

    if not wait_for_valuation():
        return 1
    if not wait_for_flow_l1():
        return 1
    if not check_valuation_cache():
        return 1

    # resume 补漏两轮：仅针对无缓存的失败标的，已缓存的不重拉
    for rnd in (1, 2):
        rc = run("fetch_ftshare_all.py",
                 ["--kind", "valuation", "--resume", "--workers", "4"],
                 f"估值补漏#{rnd}")
        if rc != 0:
            return rc
        manifest = VAL_RAW / "manifest.json"
        import json
        failed = json.loads(manifest.read_text(encoding="utf-8")).get("failed", {})
        log(f"估值补漏#{rnd} 后失败 {len(failed)}")
        if not failed:
            break

    # finalize：合并 raw -> L1。已落盘的源直接跳过，避免重复 finalize
    # 触发 staging 批量删除安全确认（1,416 文件 > 阈值 50）导致误判失败。
    L1 = {
        "valuation": (VAL_L1, 2164),
        "flow": (FLOW_L1, 707),
    }
    for kind, (l1_dir, min_partitions) in L1.items():
        if l1_dir.exists() and len(list(l1_dir.glob("date=*"))) >= min_partitions:
            log(f"落盘 {kind}: 已存在完整 L1（≥{min_partitions} 分区），跳过")
            continue
        rc = run("fetch_ftshare_all.py",
                 ["--kind", kind, "--finalize", "--verify"],
                 f"落盘 {kind}")
        if rc != 0:
            return rc

    # 构建 fused_deep
    rc = run("build_fused_all.py",
             ["--deep-source", "ftshare_all", "--base", "market_daily_full",
              "--out", "fused_deep"],
             "构建 fused_deep")
    if rc != 0:
        return rc
    if not DEEP_L1.exists():
        log("ERROR fused_deep 未生成")
        return 1

    # 覆盖率校验
    lf = pl.scan_parquet(str(DEEP_L1 / "date=*" / "*.parquet"))
    schema = lf.collect_schema()
    cols = [c for c in ("market_cap", "pe_ratio", "pb_ratio", "main_net_inflow")
            if c in schema]
    agg = lf.select([
        pl.col(c).is_not_null().sum().alias(c) for c in cols
    ] + [pl.len().alias("n_rows")]).collect().row(0, named=True)
    log(f"fused_deep 行数 {agg['n_rows']}，非空："
        + ", ".join(f"{c}={agg[c]}" for c in cols))
    log("=== 全部收尾完成 ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
