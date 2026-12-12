"""血统图测试。

覆盖：
1. 从事件流重建
2. 追溯祖先
3. 追溯后代
4. 节点数量
"""
import pytest

from quant_swarm.core.lineage import LineageGraph, NodeType
from quant_swarm.core.event_log import SqliteEventLog


def _make_graph(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    return LineageGraph(log), log


def test_rebuild_factor_nodes(tmp_path):
    """从事件流重建因子节点。"""
    graph, log = _make_graph(tmp_path)
    log.append("tree_node_added", {
        "fid": "f1", "family": "momentum", "parent_fids": [],
    })
    log.append("tree_node_added", {
        "fid": "f2", "family": "momentum", "parent_fids": ["f1"],
    })
    graph.rebuild()
    assert graph.size() >= 2


def test_get_ancestors(tmp_path):
    """追溯祖先。"""
    graph, log = _make_graph(tmp_path)
    log.append("tree_node_added", {
        "fid": "f1", "family": "momentum", "parent_fids": [],
    })
    log.append("tree_node_added", {
        "fid": "f2", "family": "momentum", "parent_fids": ["f1"],
    })
    log.append("tree_node_added", {
        "fid": "f3", "family": "momentum", "parent_fids": ["f2"],
    })
    graph.rebuild()
    ancestors = graph.get_ancestors("f3")
    ancestor_ids = {a.node_id for a in ancestors}
    assert "f1" in ancestor_ids
    assert "f2" in ancestor_ids


def test_get_descendants(tmp_path):
    """追溯后代。"""
    graph, log = _make_graph(tmp_path)
    log.append("tree_node_added", {
        "fid": "f1", "family": "momentum", "parent_fids": [],
    })
    log.append("tree_node_added", {
        "fid": "f2", "family": "momentum", "parent_fids": ["f1"],
    })
    log.append("tree_node_added", {
        "fid": "f3", "family": "momentum", "parent_fids": ["f1"],
    })
    graph.rebuild()
    descendants = graph.get_descendants(NodeType.FACTOR, "f1")
    desc_ids = {d.node_id for d in descendants}
    assert "f2" in desc_ids
    assert "f3" in desc_ids


def test_ancestors_empty_for_root(tmp_path):
    """根节点无祖先。"""
    graph, log = _make_graph(tmp_path)
    log.append("tree_node_added", {
        "fid": "f1", "family": "momentum", "parent_fids": [],
    })
    graph.rebuild()
    assert graph.get_ancestors("f1") == []