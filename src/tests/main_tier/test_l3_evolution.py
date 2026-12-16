"""
L3 演化测试。

1. 演化树只增不减
2. 父代必须存在
3. 父代哈希锚定
4. 精英池淘汰不删树
5. Pareto 排序
6. 结构距离
7. 拥挤度分层
8. 探索配额可调
"""
import pytest
import numpy as np

from qagents.l3_evolution.factor import Factor
from qagents.l3_evolution.engine import EvolutionEngine
from qagents.l3_evolution.tree import EvolutionTree
from qledger.event_log import SqliteEventLog


def _make_engine(tmp_path, **kwargs):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    return EvolutionEngine(event_log=log, **kwargs)


def _make_evaluated_factor(fid, family, code, sharpe, gain, depth=3):
    return Factor(fid=fid, family=family, code=code, ast_depth=depth,
                  sharpe=sharpe, marginal_gain=gain)


def test_tree_only_grows(tmp_path):
    eng = _make_engine(tmp_path)
    f1 = Factor("f1", "momentum", "ts_mean(returns, 20)", 2)
    eng.tree.add(f1)
    with pytest.raises(ValueError):
        eng.tree.add(f1)


def test_tree_parent_must_exist(tmp_path):
    eng = _make_engine(tmp_path)
    f2 = Factor("f2", "momentum", "ts_mean(returns, 20)", 2,
                parent_fids=("nonexistent",))
    with pytest.raises(ValueError) as exc_info:
        eng.tree.add(f2)
    assert "不在树中" in str(exc_info.value)


def test_tree_hash_integrity(tmp_path):
    eng = _make_engine(tmp_path)
    f1 = Factor("f1", "momentum", "ts_mean(returns, 20)", 2)
    eng.tree.add(f1)
    f2 = Factor("f2", "momentum", "ts_mean(returns, 25)", 2, parent_fids=("f1",))
    eng.tree.add(f2)
    assert not eng.tree.verify_integrity()


def test_pareto_front(tmp_path):
    eng = _make_engine(tmp_path)
    a = _make_evaluated_factor("fa", "momentum", "a", 0.5, 0.1, 4)
    b = _make_evaluated_factor("fb", "momentum", "b", 0.6, 0.2, 3)
    c = _make_evaluated_factor("fc", "value", "c", 0.7, 0.05, 5)
    for f in (a, b, c):
        eng.tree.add(f)
        eng.pool.admit(f)
    front = eng.pareto_front()
    fids = {f.fid for f in front}
    assert "fa" not in fids
    assert "fb" in fids
    assert "fc" in fids


def test_elite_evict_keeps_tree(tmp_path):
    eng = _make_engine(tmp_path, max_pool_size=2)
    fs = [
        _make_evaluated_factor(f"f{i}", "momentum", f"code_{i}", 0.1 * i, 0.01 * i)
        for i in range(1, 5)
    ]
    for f in fs:
        eng.tree.add(f)
        eng.admit(f, check_crowding=False)
    assert eng.pool.size() <= 2
    assert eng.tree.size() == 4


def test_structural_distance(tmp_path):
    eng = _make_engine(tmp_path, min_structural_distance=0.30)
    f1 = _make_evaluated_factor(
        "f1", "momentum", "ts_mean(returns, 20) - ts_mean(returns, 60)", 0.5, 0.1)
    eng.tree.add(f1)
    eng.admit(f1, check_crowding=False)
    f2 = _make_evaluated_factor(
        "f2", "momentum", "ts_mean(returns, 21) - ts_mean(returns, 60)", 0.55, 0.11)
    eng.tree.add(f2)
    assert not eng.admit(f2, check_crowding=False)


def test_exploration_ratio_update(tmp_path):
    eng = _make_engine(tmp_path, exploration_ratio=0.2)
    assert eng.evolution.exploration_ratio == 0.2
    eng.update_exploration(0.35)
    assert eng.evolution.exploration_ratio == 0.35
    eng.update_exploration(0.9)
    assert eng.evolution.exploration_ratio == 0.50
    eng.update_exploration(0.01)
    assert eng.evolution.exploration_ratio == 0.05