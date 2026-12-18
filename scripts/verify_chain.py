#!/usr/bin/env python3
"""
校验事件链完整性。

用法：
    python scripts/verify_chain.py [--path events.db]

支持 SQLite（生产事实源，按魔数识别，无视后缀）与 JSONL（旧备份格式）。

退出码：
    0 = 链完整
    1 = 链不完整（有篡改或断裂）
"""
import argparse
import sys
from pathlib import Path

# 确保 src 在 sys.path 中
_SRC = Path(__file__).resolve().parent.parent / "src"
if _SRC.exists() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))


def main():
    parser = argparse.ArgumentParser(description="校验事件链完整性")
    parser.add_argument("--path", default="events.db",
                        help="事件流文件路径（默认 events.db；SQLite 或 JSONL，按魔数识别）")
    parser.add_argument("--verbose", action="store_true",
                        help="输出详细信息")
    args = parser.parse_args()

    path = Path(args.path)
    if not path.exists():
        print(f"[ERROR] 事件流文件不存在: {path}")
        return 1

    from qledger.event_log import ChainVerifier

    if args.verbose:
        kind = "SQLite" if ChainVerifier.is_sqlite(str(path)) else "JSONL"
        print(f"校验事件流（{kind}）: {path}")

    errors, n_events = ChainVerifier.verify_from_path(str(path))

    if not errors:
        print(f"[OK] 事件链完整: {path}")
        print(f"[INFO] 事件数: {n_events}")
        return 0

    print(f"[FAIL] 事件链不完整: {len(errors)} 个错误")
    for i, err in enumerate(errors[:20], 1):
        print(f"  {i}. {err}")
    if len(errors) > 20:
        print(f"  ... 还有 {len(errors) - 20} 个错误")
    return 1


if __name__ == "__main__":
    sys.exit(main())