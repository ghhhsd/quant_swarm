"""Feed one NeoData fund_flow result batch with verification, then mark it done.

Designed for parallel MCP calls: each result is persisted to a distinct file on
C:, which PowerShell passes here via --src. We verify the codes present in the
result are a subset of the expected batch codes before feeding, so a mix-up
between parallel results can never corrupt the shards or the state file.

Usage:
  python push_batch.py --start 20190701 --end 20191227 \
      --codes "002498.SZ,..." --src "C:\\...\\tool-results\\mcp-....txt"
  python push_batch.py --start ... --end ... --codes "..." --empty
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
import fetch_neodata_flow as F  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    ap.add_argument("--codes", required=True, help="comma-separated expected codes for this batch")
    ap.add_argument("--src", default="", help="MCP result file; empty string => no-data batch")
    a = ap.parse_args()

    codes = a.codes.split(",")
    if a.src:
        p = Path(a.src)
        if not p.exists():
            sys.exit("SRC_NOT_FOUND: " + str(p))
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, list):
            arr = data
        elif isinstance(data, dict):
            arr = data.get("result", data.get("data", []))
        else:
            arr = []
        got = sorted({x.get("code") for x in arr if isinstance(x, dict) and x.get("code")})
        if not got:
            sys.exit("SRC_EMPTY: " + str(p))
        unexpected = [c for c in got if c not in set(codes)]
        if unexpected:
            sys.exit("CODE_MISMATCH unexpected=" + repr(unexpected) + " expected=" + repr(codes))
        F.feed_result(str(p))
        print("FED", len(got), "codes", "rows-file", str(p))

    F.mark_done(codes, a.start, a.end)
    print("MARKED", a.start, a.end, len(codes))


if __name__ == "__main__":
    main()
