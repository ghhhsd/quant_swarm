"""Run N NeoData fund-flow gap-filling batches end-to-end, unattended.

Each batch: --next -> direct MCP query -> --feed -> --mark.
State and shards live only under D:/quant_data.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = ROOT / ".venv" / "Scripts" / "python.exe"
FETCH = ROOT / "scripts" / "fetch_neodata_flow.py"
CLIENT = ROOT / "scripts" / "neodata_mcp_client.py"
TMP = Path("D:/quant_data/raw/neodata_flow/tmp/auto")
STATE = Path("D:/quant_data/raw/neodata_flow/state.json")


def run(script: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run([str(PY), str(script), *args], cwd=ROOT,
                          capture_output=True, text=True, encoding="utf-8", errors="replace")


def state_counts() -> tuple[int, int, int]:
    st = json.loads(STATE.read_text(encoding="utf-8"))
    return st["total"], st["done_count"], st["pending_count"]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--batches", type=int, default=20)
    ap.add_argument("--pause", type=float, default=0.3)
    a = ap.parse_args()
    TMP.mkdir(parents=True, exist_ok=True)

    total0, done0, pending0 = state_counts()
    done = 0
    fed_rows = 0
    empty = 0
    errors: list[str] = []
    log: list[str] = []

    for i in range(1, a.batches + 1):
        nxt = run(FETCH, ["--next"])
        if nxt.returncode != 0:
            errors.append(f"next failed: {nxt.stderr.strip()[:200]}")
            break
        out = nxt.stdout.strip()
        if out == "ALL_DONE":
            log.append("ALL_DONE reached")
            break
        try:
            task = json.loads(out)
        except json.JSONDecodeError:
            errors.append(f"bad --next output: {out[:200]}")
            break
        start, end, codes = task["start"], task["end"], task["codes"]
        src = TMP / f"batch_{start}_{end}_{i:04d}.json"

        q = run(CLIENT, ["--codes", codes, "--start", start, "--end", end,
                         "--out", str(src), "--limit", "100"])
        if q.returncode != 0:
            errors.append(f"query failed {start}~{end}: {q.stderr.strip()[:300]}")
            break
        data = json.loads(src.read_text(encoding="utf-8"))
        rows = sum(len(x.get("data", [])) for x in data.get("result", []))
        if rows:
            f = run(FETCH, ["--feed", str(src)])
            if f.returncode != 0:
                errors.append(f"feed failed {start}~{end}: {f.stderr.strip()[:200]}")
                break
            fed_rows += rows
        else:
            empty += 1

        mark = f"{start},{end}," + "|".join(codes.split(","))
        m = run(FETCH, ["--mark", mark])
        if m.returncode != 0:
            errors.append(f"mark failed {start}~{end}: {m.stderr.strip()[:200]}")
            break
        done += 1
        log.append(f"{done:03d} {start}~{end} rows={rows}")
        if a.pause:
            time.sleep(a.pause)

    total, done_now, pending = state_counts()
    print(json.dumps({
        "started": {"total": total0, "done": done0, "pending": pending0},
        "batched": done, "rows_fed": fed_rows, "empty_batches": empty,
        "finished": {"total": total, "done": done_now, "pending": pending},
        "errors": errors, "log": log[-5:],
    }, ensure_ascii=False))
    if errors:
        sys.exit(1)


if __name__ == "__main__":
    main()
