"""同花顺 Market Dumps 下载器（v6.24）。

三个端点（fuyao.aicubes.cn，不限累计调用次数）：
  daily-k              全市场约 10 年日K（未复权）  实测 172.85 MB / 1,031 万行 / 5,571 只
  daily-k-10d          全市场最近 10 交易日           实测 1.03 MB
  adjustment-factors   全市场复权事件（全量）         实测 0.28 MB

关键约束：
1. 预签名 URL 有效期约 5 分钟 —— 必须在同一进程内「签发 → 立即下载」，不得持久化 URL。
2. API Key 从环境变量 THS_KEY 读取，不明文落代码、不写日志。
3. 落盘目录 raw/ths_dump/{snapshot_date}/，同名已存在默认跳过（--force 覆盖）。

纪律：本脚本只负责取数落盘。入库、复权推导、清洗在后续步骤做，
     不得在 Orchestrator 运行时调用。

用法：
    export THS_KEY=<your-key>
    python scripts/fetch_ths_dump.py                # 全部三个
    python scripts/fetch_ths_dump.py --kinds daily-k-10d
    python scripts/fetch_ths_dump.py --force
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = "https://fuyao.aicubes.cn/api/dump/market-dumps"
KINDS = ("daily-k", "daily-k-10d", "adjustment-factors")
DEFAULT_OUT = Path(r"D:\quant_data\raw\ths_dump")
TIMEOUT_SIGN = 40
TIMEOUT_DL = 300


def _key() -> str:
    k = os.environ.get("THS_KEY", "").strip()
    if not k:
        raise SystemExit("缺少 THS_KEY 环境变量（同花顺 fuyao.aicubes.cn/admin 签发）")
    return k


def _get(url: str, key: str | None, timeout: int) -> bytes:
    req = urllib.request.Request(url)
    req.add_header("User-Agent", "quant-swarm/6.24")
    if key:
        req.add_header("X-api-key", key)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def sign(kind: str, key: str) -> str:
    """签发预签名 URL。返回前不落日志，调用方拿到后立刻用。"""
    raw = _get(f"{BASE}/{kind}/download-url", key, TIMEOUT_SIGN)
    payload = json.loads(raw.decode("utf-8"))
    code = payload.get("code")
    if code != 0:
        raise RuntimeError(f"{kind} 签发失败: code={code} message={payload.get('message')}")
    data = payload.get("data") or {}
    url = data.get("presigned_url")
    if not url:
        raise RuntimeError(f"{kind} 签发成功但无 presigned_url: {str(payload)[:200]}")
    return url


def fetch_one(kind: str, key: str, out_dir: Path, force: bool = False) -> dict:
    dest = out_dir / f"{kind}.parquet"
    if dest.exists() and not force:
        mb = dest.stat().st_size / 1024 / 1024
        print(f"[skip] {kind} 已存在 {mb:.2f} MB -> {dest}")
        return {"kind": kind, "status": "skipped", "path": str(dest), "bytes": dest.stat().st_size}

    t0 = time.time()
    url = sign(kind, key)          # 5 分钟倒计时开始
    blob = _get(url, None, TIMEOUT_DL)   # 预签名 URL 自带授权，不再传 header
    dt_dl = time.time() - t0

    if not blob.startswith(b"PAR1"):
        raise RuntimeError(f"{kind} 下载内容非 Parquet（前 4 字节 {blob[:4]!r}，{len(blob)} 字节）")

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".parquet.part")
    tmp.write_bytes(blob)
    tmp.replace(dest)
    mb = len(blob) / 1024 / 1024
    print(f"[ok]   {kind} {mb:.2f} MB / {dt_dl:.1f}s -> {dest}")
    return {"kind": kind, "status": "ok", "path": str(dest), "bytes": len(blob), "sec": round(dt_dl, 1)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="同花顺 Market Dumps 下载")
    ap.add_argument("--kinds", nargs="+", default=list(KINDS), choices=list(KINDS))
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--force", action="store_true", help="覆盖已存在文件")
    args = ap.parse_args(argv)

    key = _key()
    snap = dt.date.today().isoformat()
    out_dir = args.out / snap
    out_dir.mkdir(parents=True, exist_ok=True)

    results = []
    failed = 0
    for kind in args.kinds:
        try:
            results.append(fetch_one(kind, key, out_dir, args.force))
        except (urllib.error.URLError, TimeoutError, RuntimeError) as e:
            failed += 1
            print(f"[FAIL] {kind}: {type(e).__name__}: {e}", file=sys.stderr)
            results.append({"kind": kind, "status": "failed", "error": f"{type(e).__name__}: {e}"})

    manifest = {"snapshot_date": snap, "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
                "results": results}
    (out_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nmanifest -> {out_dir / 'manifest.json'}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
