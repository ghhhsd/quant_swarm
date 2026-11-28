"""
数据落盘布局约定（v5.7 真实数据接入：离线导入）。

关键设计：
1. 单一根目录 DataLayout，约定 raw / parquet / events 三层目录。
2. 延续存储协议 §1：raw=离线原始文件（只读来源），parquet=L1 物化层
   （date=*/data.parquet 分区，不可变），events=L0 事件流（可审计）。
3. 默认根目录 D:\\quant_data（用户指定），不落 C 盘、不塞进代码仓库。
4. 只做"路径约定"，不做导入逻辑——导入逻辑在 ingest.py。

为什么单独一个模块：
- 多个数据源（价量/财报/资金流）共享同一落盘布局，路径约定不能散落各处。
- 后续 tushare 增量、财报 PIT 导入都复用这套目录，保持一致。
"""
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


DEFAULT_DATA_ROOT = r"D:\quant_data"


@dataclass
class DataLayout:
    """
    数据落盘布局。

    root/
    ├── raw/         离线原始文件（CSV/Parquet，只读来源）
    ├── parquet/     L1 物化层（分区 Parquet，不可变，走提交器）
    └── events/      L0 事件流（append-only，可审计）
    """
    root: Path

    def __init__(self, root: Optional[str] = None):
        self.root = Path(root) if root else Path(DEFAULT_DATA_ROOT)

    # --- 目录 ---
    @property
    def raw_dir(self) -> Path:
        return self.root / "raw"

    @property
    def parquet_dir(self) -> Path:
        return self.root / "parquet"

    @property
    def events_dir(self) -> Path:
        return self.root / "events"

    def ensure_dirs(self) -> "DataLayout":
        """确保三层目录存在（幂等）。"""
        for d in (self.raw_dir, self.parquet_dir, self.events_dir):
            d.mkdir(parents=True, exist_ok=True)
        return self

    def source_parquet_dir(self, source_id: str) -> Path:
        """
        某数据源的 L1 物化目录：parquet/<source_id>/
        内部再按 date=* 分区。不同数据源（price/fundamental/...）隔离，
        避免字段 schema 冲突。
        """
        return self.parquet_dir / source_id

    def to_dict(self):
        return {
            "root": str(self.root),
            "raw_dir": str(self.raw_dir),
            "parquet_dir": str(self.parquet_dir),
            "events_dir": str(self.events_dir),
        }
