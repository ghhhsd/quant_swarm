"""同花顺全市场日线每日更新入口（v6.24）。

一条命令完成：下载最新 dump → 重建 market_daily。

为什么每天全量重建而不是跑增量：
    后复权因子 = 从窗口起点到当日的全部事件累乘，增量方式需要持久化因子状态，
    一旦状态漂移会导致历史价格整体错位且难以发现。全量重建耗时实测量级：
    下载约 144 秒（174 MB）+ 构建约 25 秒 ≈ 3 分钟，成本可接受，
    换来的是「无状态、可重跑、结果只取决于输入」——出问题直接重跑即可。

    若日后带宽成为瓶颈，可改用 `daily-k-10d`（1 MB / 8 秒）只刷新最近分区，
    但必须保留全量重建能力作为兜底（本地落后 > 7 交易日时官方也建议回全量）。

用法：
    export THS_KEY=<your-key>
    python scripts/run_ths_daily.py                 # 下载 + 重建
    python scripts/run_ths_daily.py --skip-fetch    # 只用已有 dump 重建
    python scripts/run_ths_daily.py --check         # 只检查近 5 日新鲜度

建议挂到每日收盘后（约 17:30 之后，官方 T+1 更新）。
"""
from __future__ import annotations

import argparse
import datetime as dt
import subprocess
import sys
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable
DUMP_ROOT = Path(r"D:\quant_data\raw\ths_dump")
MARKET_DIR = Path(r"D:\quant_data\parquet\market_daily")


def latest_dump() -> Path | None:
    if not DUMP_ROOT.exists():
        return None
    snaps = sorted([d for d in DUMP_ROOT.iterdir() if d.is_dir()], reverse=True)
    for s in snaps:
        if (s / "daily-k.parquet").exists():
            return s
    return None


def check_freshness(days: int = 5) -> int:
    """报告 market_daily 最近若干交易日的标的数与新鲜度。"""
    if not MARKET_DIR.exists():
        print(f"[check] {MARKET_DIR} 不存在")
        return 1
    parts = sorted([d.name for d in MARKET_DIR.iterdir()
                    if d.is_dir() and d.name.startswith("date=")], reverse=True)[:days]
    if not parts:
        print("[check] 无分区")
        return 1
    print(f"[check] 最近 {len(parts)} 个分区：")
    for name in sorted(parts):
        day = name.split("=", 1)[1]
        f = MARKET_DIR / name / "data.parquet"
        if not f.exists():
            print(f"  {day} 缺失 data.parquet")
            continue
        df = pl.read_parquet(f, columns=["asset", "returns"])
        n = df.height
        nan_ret = df["returns"].null_count()
        print(f"  {day}  {n:5d} 标的  returns 空 {nan_ret}")
    return 0


def run(cmd: list[str]) -> int:
    print(f"[run] {' '.join(cmd[1:])}")
    return subprocess.call(cmd, cwd=str(ROOT))


def load_dotenv_key() -> None:
    """环境变量未设时从项目 .env 读取 THS_KEY（.env 已 gitignore）。

    供 automation 无人值守调用：不在命令行/prompt 明文传 key。
    只读取 THS_KEY 一行，忽略其他配置，避免污染进程环境。
    """
    import os
    if os.environ.get("THS_KEY"):
        return
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("THS_KEY="):
            value = line.split("=", 1)[1].strip().strip('"').strip("'")
            if value:
                os.environ["THS_KEY"] = value
            break


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="同花顺全市场日线每日更新")
    ap.add_argument("--skip-fetch", action="store_true", help="跳过下载，用已有 dump 重建")
    ap.add_argument("--check", action="store_true", help="只检查新鲜度")
    ap.add_argument("--force", action="store_true", help="覆盖已有分区")
    args = ap.parse_args(argv)

    if args.check:
        return check_freshness()

    # 无人值守：从 .env 注入 key（仅子进程继承，不进版本库）
    load_dotenv_key()

    if not args.skip_fetch:
        rc = run([PY, "scripts/fetch_ths_dump.py"])
        if rc != 0:
            print("[fail] 下载失败，终止（不重建，避免用旧数据覆盖新结论）", file=sys.stderr)
            return rc

    snap = latest_dump()
    if snap is None:
        print("[fail] 未找到可用 dump", file=sys.stderr)
        return 1
    print(f"[info] 使用 dump: {snap}")

    rc = run([PY, "scripts/build_market_daily.py", "--dump", str(snap),
              *(["--force"] if args.force else [])])
    if rc != 0:
        print("[fail] 构建失败", file=sys.stderr)
        return rc

    print()
    check_freshness()
    print(f"\n[done] {dt.datetime.now().isoformat(timespec='seconds')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
