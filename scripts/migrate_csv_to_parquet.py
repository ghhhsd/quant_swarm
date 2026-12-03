#!/usr/bin/env python3
"""
CSV → Parquet 迁移脚本。

用法：
    python scripts/migrate_csv_to_parquet.py \\
        --csv data.csv \\
        --parquet-dir data/ \\
        --batch-id migration_001

步骤：
1. 读 CSV（try_parse_dates）
2. dtype 强制（float64 / tz-naive date / null）
3. 按 date 分区写 Parquet
4. 提交清单写事件流
"""
import argparse
import sys
from pathlib import Path

# 确保 src 在 sys.path 中
_SRC = Path(__file__).resolve().parent.parent / "src"
if _SRC.exists() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))


def main():
    parser = argparse.ArgumentParser(description="CSV → Parquet 迁移")
    parser.add_argument("--csv", required=True, help="CSV 文件路径")
    parser.add_argument("--parquet-dir", required=True,
                        help="Parquet 输出目录")
    parser.add_argument("--batch-id", default="migration_001",
                        help="批次 ID")
    parser.add_argument("--row-group-size", type=int, default=None,
                        help="Parquet row_group 大小")
    args = parser.parse_args()

    from quant_swarm.core.data import migrate_csv_to_parquet

    print(f"迁移 {args.csv} → {args.parquet_dir}/")
    migrate_csv_to_parquet(
        csv_path=args.csv,
        parquet_dir=args.parquet_dir,
        batch_id=args.batch_id,
    )
    print("迁移完成")
    return 0


if __name__ == "__main__":
    sys.exit(main())