"""Auto-match persisted NeoData fund_flow result files to pending batches.

Scans the WorkBuddy tool-results directory for fund_flow result files that have
not yet been consumed, extracts the set of codes present in each, matches that
set to a pending batch (from state.json), feeds the result and marks the batch.

A consumed-file ledger prevents double-feeding when the script is re-run.
Empty results are NOT auto-fed: they are handled by explicit --codes --empty
calls from the conversation (per user's "no empty feed" rule we only mark).

Usage:
  python auto_dispatch.py            # dispatch all unconsumed result files
  python auto_dispatch.py --dry      # just report matches, do not feed/mark
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
import fetch_neodata_flow as F  # noqa: E402

TR_DIR = Path(
    r"C:\Users\Galax\.workbuddy\projects\d-softwares-IDE-workSpace-quant_swarm"
    r"\fd799b40-7219-4695-a551-0d02ca4c0b6e\tool-results"
)
LEDGER = Path(r"D:\quant_data\raw\neodata_flow\tmp\consumed_files.json")


def load_ledger() -> set[str]:
    if LEDGER.exists():
        return set(json.loads(LEDGER.read_text(encoding="utf-8")))
    return set()


def save_ledger(items: set[str]) -> None:
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    LEDGER.write_text(json.dumps(sorted(items), ensure_ascii=False), encoding="utf-8")


def result_meta(path: Path) -> tuple[set[str], set[str]]:
    """Return (codes, trading_dates) present in a fund_flow result file."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        arr = data
    elif isinstance(data, dict):
        arr = data.get("result", data.get("data", []))
    else:
        arr = []
    codes: set[str] = set()
    dates: set[str] = set()
    for x in arr:
        if not isinstance(x, dict):
            continue
        if x.get("code"):
            codes.add(x["code"])
        for rec in x.get("data", []):
            if isinstance(rec, dict) and rec.get("trading_date"):
                dates.add(str(rec["trading_date"]))
    return codes, dates


def pending_batches() -> list[tuple[str, str, list[str]]]:
    st = json.loads(F.STATE.read_text(encoding="utf-8"))
    done = {(t[0], t[1], tuple(t[2])) for t in st.get("done", [])}
    out = []
    for w in F.build_windows():
        uni = F.load_universe()
        for i in range(0, len(uni), F.BATCH_SIZE):
            b = uni[i:i + F.BATCH_SIZE]
            if (w[0], w[1], tuple(b)) in done:
                continue
            out.append((w[0], w[1], b))
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()

    ledger = load_ledger()
    files = [
        p for p in TR_DIR.glob("mcp-neodata-fund_flow-*.txt")
        if p.name not in ledger and "-render-" not in p.name
    ]
    files += [
        p for p in TR_DIR.glob("chatcmpl-tool-*.txt")
        if p.name not in ledger and "-render-" not in p.name
    ]
    if not files:
        print("NO_NEW_FILES")
        return

    pending = pending_batches()

    dispatched = 0
    unmatched: list[str] = []
    for p in sorted(files, key=lambda x: x.stat().st_mtime):
        try:
            codes, dates = result_meta(p)
        except Exception as ex:
            unmatched.append(f"{p.name}: parse-error {ex}")
            continue
        if not codes:
            # empty result -> not auto-fed; mark consumed so it is not retried blindly
            unmatched.append(f"{p.name}: EMPTY_RESULT")
            ledger.add(p.name)
            continue
        # Match by (a) all codes belong to the batch and (b) all trading dates
        # fall inside the batch window. This disambiguates the same 10 codes
        # reused across the 10 time windows.
        matches = [
            (s, e, b) for (s, e, b) in pending
            if codes.issubset(set(b)) and all(s <= d <= e for d in dates)
        ]
        if len(matches) != 1:
            unmatched.append(
                f"{p.name}: {len(matches)} pending batches match codes={sorted(codes)} "
                f"dates=[{min(dates) if dates else '-'}..{max(dates) if dates else '-'}]"
            )
            continue
        s, e, expected = matches[0]
        if not a.dry:
            F.feed_result(str(p))
            F.mark_done(expected, s, e)
            ledger.add(p.name)
            print(f"DISPATCHED {p.name} -> {s}~{e} {len(codes)} codes")
        else:
            print(f"DRY {p.name} -> {s}~{e} {sorted(codes)}")
        dispatched += 1

    save_ledger(ledger)
    print(f"TOTAL_DISPATCHED {dispatched}")
    for u in unmatched:
        print("UNMATCHED", u)


if __name__ == "__main__":
    main()
