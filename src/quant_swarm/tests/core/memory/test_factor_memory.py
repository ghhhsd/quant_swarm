"""因子记忆测试。

覆盖：
1. 从事件流重建
2. 按状态查询
3. 按族查询
4. 状态转移应用
"""
import pytest

from quant_swarm.core.memory import FactorMemory, FactorState
from quant_swarm.core.event_log import SqliteEventLog


def _make_memory(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    return FactorMemory(log), log


def test_rebuild_from_events(tmp_path):
    """从事件流重建。"""
    memory, log = _make_memory(tmp_path)
    log.append("tree_node_added", {
        "fid": "f1", "family": "momentum",
    })
    log.append("tree_node_added", {
        "fid": "f2", "family": "value",
    })
    memory.rebuild()
    assert memory.size() == 2
    assert memory.get("f1").family == "momentum"


def test_state_transition_applied(tmp_path):
    """状态转移应用。"""
    memory, log = _make_memory(tmp_path)
    log.append("tree_node_added", {"fid": "f1", "family": "momentum"})
    log.append("factor_state_transition", {
        "fid": "f1", "to_state": "watch",
    })
    memory.rebuild()
    assert memory.get("f1").state == FactorState.WATCH


def test_get_by_state(tmp_path):
    """按状态查询。"""
    memory, log = _make_memory(tmp_path)
    log.append("tree_node_added", {"fid": "f1", "family": "momentum"})
    log.append("tree_node_added", {"fid": "f2", "family": "value"})
    log.append("factor_state_transition", {
        "fid": "f1", "to_state": "retired",
    })
    memory.rebuild()
    retired = memory.get_by_state(FactorState.RETIRED)
    assert len(retired) == 1
    assert retired[0].fid == "f1"


def test_get_by_family(tmp_path):
    """按族查询。"""
    memory, log = _make_memory(tmp_path)
    log.append("tree_node_added", {"fid": "f1", "family": "momentum"})
    log.append("tree_node_added", {"fid": "f2", "family": "momentum"})
    log.append("tree_node_added", {"fid": "f3", "family": "value"})
    memory.rebuild()
    momentum = memory.get_by_family("momentum")
    assert len(momentum) == 2


def test_active_factors(tmp_path):
    """活跃因子列表。"""
    memory, log = _make_memory(tmp_path)
    log.append("tree_node_added", {"fid": "f1", "family": "momentum"})
    log.append("tree_node_added", {"fid": "f2", "family": "value"})
    log.append("factor_state_transition", {
        "fid": "f2", "to_state": "retired",
    })
    memory.rebuild()
    active = memory.get_active_factors()
    assert "f1" in active
    assert "f2" not in active