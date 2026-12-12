"""DuckDB 派生/列式投影层（白纸 v2 B2/C2，v6.25 续·任务 9）。

白纸「SQLite 管记、DuckDB 管算」的「算」这一半：SQLite 事实源（L0）是
append-only 真相源，DuckDB（L2 派生层，`tier_contract.StorageTier.L2_DERIVED`）
做**列式投影/索引/报表**，是随时可删可重建的加速结构，不是第二真相源。

设计约束：
- **可选依赖**：duckdb 不在 pyproject 必装依赖里（对齐 lightgbm 的处理）。
  `DUCKDB_AVAILABLE` 标记可用性；缺依赖时投影函数返回 `None`/抛
  `DuckDBUnavailable`，调用方据此 skip，而非静默降级。
- **只读投影**：DuckDB 通过 `ATTACH ... (TYPE sqlite)` 只读挂载 SQLite 事实源，
  或 `read_parquet` 读 L1 物化层，绝不写回 L0/L1。投影损坏 = 重建，零风险。
- **可重建**：所有投影函数幂等，同一事实源两次投影结果一致（无隐状态）。

本模块只做「投影查询」，不做「写」——写只经 SQLite 事实源唯一写口。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

try:
    import duckdb  # noqa: F401
    DUCKDB_AVAILABLE = True
except ImportError:  # pragma: no cover - 可选依赖未安装时触发
    duckdb = None  # type: ignore
    DUCKDB_AVAILABLE = False


class DuckDBUnavailable(RuntimeError):
    """duckdb 可选依赖未安装，列式投影不可用（调用方应 skip 而非静默降级）。"""

    def __init__(self):
        super().__init__(
            "DuckDB 派生层不可用：duckdb 未安装（可选依赖，pip install duckdb）"
        )


def _require_duckdb():
    if not DUCKDB_AVAILABLE:
        raise DuckDBUnavailable()


def attach_sqlite(db_path: str) -> Any:
    """把 SQLite 事实源以只读方式挂载进 DuckDB，返回连接。

    挂载后可通过 `conn.sql("SELECT ... FROM sqlite.events")` 做列式查询。
    只读挂载：投影层绝不该写回事实源。
    """
    _require_duckdb()
    conn = duckdb.connect(":memory:")
    conn.execute(f"ATTACH '{db_path}' AS sqlite (TYPE sqlite, READ_ONLY)")
    return conn


def project_scores(db_path: str) -> List[Dict[str, Any]]:
    """列式投影 scores 表：按 experiment_id 聚合分数（同锚点可比性检查的输入）。

    返回 `[{experiment_id, n_scores, mean_value, max_value}]`，按 experiment_id
    分组。这是「分数变好是否可信」的列式视角——同一 experiment_id 内的分数
    序列可比，跨 experiment_id 不可比（由 `experiment_anchor.assert_same_anchor`
    守卫）。
    """
    _require_duckdb()
    conn = attach_sqlite(db_path)
    try:
        rows = conn.execute(
            "SELECT experiment_id, COUNT(*) AS n_scores, "
            "AVG(value) AS mean_value, MAX(value) AS max_value "
            "FROM sqlite.scores GROUP BY experiment_id ORDER BY experiment_id"
        ).fetchall()
    finally:
        conn.close()
    return [
        {"experiment_id": r[0], "n_scores": int(r[1]),
         "mean_value": float(r[2]) if r[2] is not None else None,
         "max_value": float(r[3]) if r[3] is not None else None}
        for r in rows
    ]


def project_events_by_type(db_path: str) -> Dict[str, int]:
    """列式投影 events 表：按 event_type 计数（观测/报表视角）。

    纯投影，可从事件流随时重建；不承载任何业务状态。
    """
    _require_duckdb()
    conn = attach_sqlite(db_path)
    try:
        rows = conn.execute(
            "SELECT event_type, COUNT(*) FROM sqlite.events "
            "GROUP BY event_type ORDER BY event_type"
        ).fetchall()
    finally:
        conn.close()
    return {r[0]: int(r[1]) for r in rows}


def project_trial_n(db_path: str) -> Dict[str, int]:
    """列式投影 trials 表：按 batch 聚合计入 N 的试验数（N 口径的列式视角）。

    只读投影「系统派生的 N」，不提供任何写口——N 的唯一写口仍是
    `TrialRecorder`（权限层收口，本投影不绕过）。
    """
    _require_duckdb()
    conn = attach_sqlite(db_path)
    try:
        rows = conn.execute(
            "SELECT batch_id, COUNT(*) FROM sqlite.trials "
            "WHERE counted_in_n = 1 GROUP BY batch_id ORDER BY batch_id"
        ).fetchall()
    finally:
        conn.close()
    return {r[0]: int(r[1]) for r in rows}


__all__ = [
    "DUCKDB_AVAILABLE", "DuckDBUnavailable",
    "attach_sqlite", "project_scores", "project_events_by_type",
    "project_trial_n",
]
