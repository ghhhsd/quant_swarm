"""面板产物构建（生产侧）。

把原研究侧桥接层里的 ETL 职责整体搬到生产侧：
多源 left join → (date, asset) 网格补全 → 幸存者/ST 过滤 → 物化成产物。
研究侧不再执行其中任何一步。
"""
from typing import Optional, Sequence

import polars as pl

from quant_panel import DataArtifact, Provenance
from quant_ingest.aligner import MultiSourceAligner
from quant_ingest.artifact_store import ParquetArtifactStore
from quant_ingest.index_manager import MultiIndexManager
from quant_ingest.ingest import IngestPipeline
from quant_ingest.st_intervals import load_st_intervals

BUILDER_VERSION = "panel-artifact-1"

# 用户决策（2026-11-29）：主链路只认一张融合表 fused，不再做六源 join。
DEFAULT_BASE_SOURCE_ID = "fused"


def build_panel_artifact(
    store: ParquetArtifactStore, *,
    name: str,
    base_source_id: str,
    aux_source_ids: Sequence[str] = (),
    caliber: Optional[dict] = None,
    universe_df: Optional[pl.DataFrame] = None,
    st_intervals: Optional[pl.DataFrame] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    provenance: Provenance = Provenance.PUBLISHED,
) -> DataArtifact:
    """从 L1 物化层构建一个分析就绪面板产物。

    口径（caliber）默认记录所有影响内容的变换：参与源、是否启用 ST 过滤、
    是否启用股票池过滤——因此"同一源不同过滤"必然是不同产物版本。
    """
    contract = store.contract
    event_log = store.event_log
    time_field = contract.time_index_field
    asset_field = contract.asset_id_field

    pipeline = IngestPipeline(store.layout, contract=contract,
                              event_log=event_log)
    base_df = pipeline.load_parquet(base_source_id, start_date, end_date)

    aux_source_ids = list(aux_source_ids or ())
    if aux_source_ids:
        aux_dfs = {
            sid: pipeline.load_parquet(sid, start_date, end_date)
            for sid in aux_source_ids
        }
        aligner = MultiSourceAligner(
            time_field=time_field, asset_field=asset_field,
            event_log=event_log,
        )
        aligned = aligner.align(base_df, aux_dfs).df
    else:
        aligned = base_df

    manager = MultiIndexManager(
        time_field=time_field, asset_field=asset_field, event_log=event_log,
    )
    standardized = manager.standardize(aligned).df

    if st_intervals is None:
        st_intervals = load_st_intervals(store.layout)
    has_universe = universe_df is not None and universe_df.height > 0
    has_st = st_intervals is not None and st_intervals.height > 0
    if has_universe or has_st:
        from quant_ingest.universe_source import filter_universe
        standardized = filter_universe(
            standardized,
            universe_df if has_universe else pl.DataFrame(),
            time_field=time_field,
            asset_field=asset_field,
            st_intervals=st_intervals,
        )

    caliber_map = dict(caliber or {})
    caliber_map.setdefault("base_source_id", base_source_id)
    caliber_map.setdefault("aux_source_ids", ",".join(aux_source_ids))
    caliber_map.setdefault("st_filter", str(has_st))
    caliber_map.setdefault("universe_filter", str(has_universe))
    # Q16（2026-12-12）：显式传入的日期窗口进 caliber → 进产物 version 身份。
    # 只在显式传窗口时写入，不传时 caliber 与历史产物完全一致（向后兼容）——
    # 保证"钉历史窗口重建"与"当时全量构建"是同一个 version，可交叉核验。
    if start_date is not None:
        caliber_map.setdefault("window_start", str(start_date))
    if end_date is not None:
        caliber_map.setdefault("window_end", str(end_date))

    return store.write(
        name, standardized,
        caliber=caliber_map,
        builder_version=BUILDER_VERSION,
        provenance=provenance,
    )
