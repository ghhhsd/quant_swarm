"""DuckDB 派生/列式投影层测试（v6.25 续·任务 9）。

白纸「SQLite 管记、DuckDB 管算」的「算」——DuckDB 是 L2 派生层（可重建、
可丢弃），只读投影 SQLite 事实源（L0），不是第二真相源。

1. 投影 scores：按 experiment_id 聚合（同锚点可比性检查的列式视角）。
2. 投影 events：按 event_type 计数（观测/报表视角）。
3. 投影 trials：按 batch 聚合计入 N 的试验数（N 口径的列式视角，只读）。
4. 负向对照：投影结果与 SQLite 直查一致（投影忠实反映事实源，无隐状态）。
5. 负向对照：DuckDB 缺依赖时抛 DuckDBUnavailable（skip 而非静默降级）。
"""
import pytest

from quant_swarm.core.storage.duckdb_projection import (
    DUCKDB_AVAILABLE, DuckDBUnavailable,
    project_scores, project_events_by_type, project_trial_n,
)
from quant_swarm.core.event_log.sqlite_event_log import SqliteEventLog


pytestmark = pytest.mark.skipif(
    not DUCKDB_AVAILABLE, reason="duckdb 未安装（可选依赖）"
)


def _seeded_log(tmp_path):
    """构造一个含 scores/events/trials 的事实源。"""
    from quant_swarm.core.stats import TrialRecorder
    from quant_swarm.core.stats.trial_counter import (
        TrialRecord, ScreeningLevel,
    )

    log = SqliteEventLog(str(tmp_path / "proj.db"))
    log.append("factor_proposed", {"factor_id": "f1"})
    log.append("factor_proposed", {"factor_id": "f2"})
    eid = log.last_insert_id()
    log.record_score(event_ref=eid, experiment_id="exp_a",
                     producer="eval", value=0.5, n=2)
    log.record_score(event_ref=eid, experiment_id="exp_a",
                     producer="eval", value=0.7, n=2)
    log.record_score(event_ref=eid, experiment_id="exp_b",
                     producer="eval", value=0.3, n=1)

    rec = TrialRecord(batch_id="b1", hid="h1",
                      screening_level=ScreeningLevel.BACKTESTED,
                      counted_in_n=True, effective_n=1.0, timestamp=1.0)
    TrialRecorder(log).record(rec)
    return log, str(tmp_path / "proj.db")


def test_project_scores_by_experiment_id(tmp_path):
    log, path = _seeded_log(tmp_path)
    proj = project_scores(path)
    by_id = {p["experiment_id"]: p for p in proj}
    assert by_id["exp_a"]["n_scores"] == 2
    assert by_id["exp_b"]["n_scores"] == 1
    assert abs(by_id["exp_a"]["mean_value"] - 0.6) < 1e-9  # (0.5+0.7)/2
    assert abs(by_id["exp_a"]["max_value"] - 0.7) < 1e-9


def test_project_events_by_type(tmp_path):
    log, path = _seeded_log(tmp_path)
    counts = project_events_by_type(path)
    assert counts["factor_proposed"] == 2


def test_project_trial_n(tmp_path):
    log, path = _seeded_log(tmp_path)
    n = project_trial_n(path)
    assert n["b1"] == 1  # 只有 counted_in_n=1 的 trial 计入


def test_projection_matches_sqlite_direct_query(tmp_path):
    """负向对照：投影结果与 SQLite 直查一致（投影忠实反映事实源）。"""
    log, path = _seeded_log(tmp_path)
    counts = project_events_by_type(path)
    sqlite_counts = log._conn.execute(
        "SELECT event_type, COUNT(*) FROM events GROUP BY event_type"
    ).fetchall()
    assert counts == {r[0]: r[1] for r in sqlite_counts}


def test_missing_duckdb_raises_unavailable(monkeypatch):
    """负向对照：duckdb 缺失时抛 DuckDBUnavailable（skip 而非静默降级）。"""
    monkeypatch.setattr(
        "quant_swarm.core.storage.duckdb_projection.DUCKDB_AVAILABLE", False)
    monkeypatch.setattr(
        "quant_swarm.core.storage.duckdb_projection.duckdb", None)
    with pytest.raises(DuckDBUnavailable):
        project_events_by_type("whatever.db")
