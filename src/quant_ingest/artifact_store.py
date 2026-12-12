"""产物存储（生产侧）：write-once 物化 + 只读 Reader 实现。

研究侧只拿到 `quant_panel.PanelReader` 抽象；物理布局（artifacts/<name>/<version>/）
是生产侧内部事务，不出现在任何研究侧可见对象上。
"""
import json
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Mapping, Optional, Sequence, Tuple

import polars as pl

from quant_panel import (
    PanelReader, Panel, DataArtifact, QualityManifest, Provenance,
    derive_version, ArtifactNotFound, ArtifactImmutable, VersionNotPinned,
    CaliberMismatch, DEFAULT_DATA_CONTRACT,
)
from quant_ingest.layout import DataLayout
from quant_ingest.panel_builder import PanelBuilder
from quant_ingest.event_sink import EventSink
from quant_ingest.file_lock import dir_lock
from quant_ingest.events import ARTIFACT_WRITTEN, ARTIFACT_OPENED
from quant_ingest.manifest_v2 import (
    ManifestBuilderV2, compute_version_hash_v2,
)

ARTIFACT_DIRNAME = "artifacts"
_PANEL_FILE = "panel.parquet"
_META_FILE = "artifact.json"
_PIT_CANDIDATES = ("announce_date", "pit_date")


def _to_bound(value: str, dtype) -> object:
    if dtype == pl.Date:
        return date.fromisoformat(str(value))
    return str(value)


class ParquetArtifactStore(PanelReader):
    """把面板物化成产物，并按 (name, version) 只读打开。"""

    def __init__(self, layout: DataLayout, *, event_log: EventSink,
                 contract=None):
        self.layout = layout
        self.event_log = event_log
        self.contract = contract or DEFAULT_DATA_CONTRACT
        self._root = Path(layout.root) / ARTIFACT_DIRNAME
        self._manifest_builder = ManifestBuilderV2()

    # ---------------- 写侧（生产侧内部） ----------------
    def write(self, name: str, df: pl.DataFrame, *,
              caliber: Mapping[str, str],
              builder_version: str,
              provenance: Provenance = Provenance.PUBLISHED,
              pit_columns: Optional[Sequence[str]] = None,
              quality: Optional[QualityManifest] = None) -> DataArtifact:
        """物化产物。version 由身份派生，不可手写；同版本重复写入即失败。"""
        time_field = self.contract.time_index_field
        asset_field = self.contract.asset_id_field
        for must in (time_field, asset_field):
            if must not in df.columns:
                raise ValueError(f"产物长表缺少契约索引字段 {must}")

        contract_hash = self.contract.content_hash()
        manifest = self._manifest_builder.build(
            df, contract_hash, partition_key=time_field, row_group_size=None,
        )
        content_hash = compute_version_hash_v2(manifest, df)
        caliber_t = tuple(sorted((str(k), str(v)) for k, v in dict(caliber).items()))
        version = derive_version(name, caliber_t, content_hash, builder_version,
                                 provenance)

        target = self._root / name / version

        # quality / pit_columns 的缺省构建是纯计算（只读 df），锁外完成即可；
        # 锁内只需保证「判不存在 + mkdir + 写文件」原子。
        if quality is None:
            quality = self._build_quality(df)
        if pit_columns is None:
            pit_columns = tuple(c for c in _PIT_CANDIDATES if c in df.columns)

        # 多进程安全（阶段 4）：write-once 的「判版本不存在」与「创建版本目录」
        # 之间存在 TOCTOU 竞态——两个进程同时判不存在、同时 mkdir(exist_ok=False)，
        # 一个成功一个抛 FileExistsError，且写入交错会破坏产物。用文件锁把
        # 「判不存在 + mkdir + 写 panel.parquet + 写 artifact.json」收进同一临界区，
        # 使 write-once 在多进程下也是原子判定。
        with dir_lock(self._root / name):
            return self._write_locked(
                name, df, target, version, contract_hash, content_hash,
                caliber_t, builder_version, provenance, pit_columns, quality,
            )

    def _write_locked(self, name: str, df: pl.DataFrame, target: Path,
                      version: str, contract_hash: str, content_hash: str,
                      caliber_t: Tuple, builder_version: str,
                      provenance: Provenance, pit_columns,
                      quality: QualityManifest) -> DataArtifact:
        """持锁状态下执行 write-once 落盘（判存在 → mkdir → 写文件 → 落事件）。"""
        if target.exists():
            raise ArtifactImmutable(
                f"产物 {name}@{version} 已存在，产物 write-once 不可改写"
            )

        dates = df[self.contract.time_index_field].unique().to_list()
        asset_field = self.contract.asset_id_field
        artifact = DataArtifact(
            name=name,
            version=version,
            caliber=caliber_t,
            contract_hash=contract_hash,
            content_hash=content_hash,
            builder_version=builder_version,
            n_rows=df.height,
            n_dates=len(dates),
            n_assets=df[asset_field].n_unique(),
            date_range=(str(min(dates)), str(max(dates))) if dates else ("", ""),
            pit_columns=tuple(pit_columns),
            provenance=provenance,
            quality=quality,
            created_at=datetime.now(timezone.utc).isoformat(),
        )

        target.mkdir(parents=True, exist_ok=False)
        df.write_parquet(target / _PANEL_FILE)
        (target / _META_FILE).write_text(
            json.dumps(artifact.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        self.event_log.append(ARTIFACT_WRITTEN, {
            "name": name,
            "version": version,
            "caliber": dict(caliber_t),
            "contract_hash": contract_hash,
            "content_hash": content_hash,
            "builder_version": builder_version,
            "provenance": provenance.value,
            "n_rows": artifact.n_rows,
            "n_dates": artifact.n_dates,
            "n_assets": artifact.n_assets,
        })
        return artifact

    def _build_quality(self, df: pl.DataFrame) -> QualityManifest:
        n = df.height or 1
        coverage = {
            c: float(df[c].is_not_null().sum()) / n for c in df.columns
        }
        gaps = tuple(sorted(
            c for c in df.columns if df[c].is_null().all()
        ))
        return QualityManifest(field_coverage=coverage, known_gaps=gaps)

    # ---------------- 读侧（实现 PanelReader） ----------------
    def open(self, name: str, version: str, *,
             columns: Optional[Sequence[str]] = None,
             start_date: Optional[str] = None,
             end_date: Optional[str] = None) -> Panel:
        if not isinstance(version, str) or not version.strip():
            raise VersionNotPinned(
                f"打开产物 {name} 必须钉版本（无 latest / 无默认版本）"
            )
        target = self._root / name / version
        meta_path = target / _META_FILE
        if not meta_path.exists():
            raise ArtifactNotFound(f"产物不存在：{name}@{version}")

        artifact = DataArtifact.from_dict(
            json.loads(meta_path.read_text(encoding="utf-8"))
        )
        if artifact.contract_hash != self.contract.content_hash():
            raise CaliberMismatch(
                f"产物 {name}@{version} 的契约哈希与读取方不一致"
            )

        df = pl.read_parquet(target / _PANEL_FILE)
        time_field = self.contract.time_index_field
        asset_field = self.contract.asset_id_field

        if columns is not None:
            keep = [c for c in columns if c in df.columns]
            for must in (time_field, asset_field):
                if must in df.columns and must not in keep:
                    keep.append(must)
            df = df.select(keep)

        if start_date is not None:
            df = df.filter(pl.col(time_field) >= _to_bound(
                start_date, df.schema[time_field]))
        if end_date is not None:
            df = df.filter(pl.col(time_field) <= _to_bound(
                end_date, df.schema[time_field]))

        panel = PanelBuilder(self.contract).build(df)
        panel.artifact_id = artifact.version
        panel.provenance = artifact.provenance

        self.event_log.append(ARTIFACT_OPENED, {
            "name": name,
            "version": version,
            "provenance": artifact.provenance.value,
            "n_rows": df.height,
            "n_dates": len(panel.dates),
            "n_assets": len(panel.assets),
            "columns": list(columns) if columns is not None else None,
        })
        return panel

    def list_versions(self, name: str) -> Tuple[str, ...]:
        base = self._root / name
        if not base.is_dir():
            return ()
        return tuple(sorted(
            p.name for p in base.iterdir()
            if p.is_dir() and (p / _META_FILE).exists()
        ))

    def read_artifact(self, name: str, version: str) -> DataArtifact:
        """读取产物元数据（生产侧内部/运维用）。"""
        meta_path = self._root / name / version / _META_FILE
        if not meta_path.exists():
            raise ArtifactNotFound(f"产物不存在：{name}@{version}")
        return DataArtifact.from_dict(
            json.loads(meta_path.read_text(encoding="utf-8"))
        )
