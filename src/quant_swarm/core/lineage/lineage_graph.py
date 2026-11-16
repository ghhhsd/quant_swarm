"""跨层血统图（v5.1：networkx 实现，不引入 Neo4j）。

关键设计：
1. 记录 Skill → Tool → 因子的完整链路
2. 用 networkx 实现，量大了再上图库
3. 从事件流投影重建
"""
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional, Set
import networkx as nx

from core.event_log import EventLog, GLOBAL_EVENT_LOG


class NodeType(str, Enum):
    """血统节点类型。"""
    SKILL_CALL = "skill_call"
    TOOL_CALL = "tool_call"
    LLM_CALL = "llm_call"
    FACTOR = "factor"
    NARRATIVE = "narrative"


@dataclass
class LineageNode:
    """血统节点。"""
    node_type: NodeType
    node_id: str
    metadata: Dict = field(default_factory=dict)


class LineageGraph:
    """跨层血统图。"""

    def __init__(self, event_log: Optional[EventLog] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self._graph = nx.DiGraph()
        self.rebuild()

    def rebuild(self) -> None:
        """从事件流重建。"""
        self._graph = nx.DiGraph()
        # 从 tree_node_added 建因子节点
        for event in self.event_log.query("tree_node_added"):
            p = event.payload
            fid = p["fid"]
            self._graph.add_node(
                f"factor:{fid}",
                node_type=NodeType.FACTOR.value,
                family=p.get("family", "other"),
            )
            # 父代 → 子代
            for pfid in p.get("parent_fids", []):
                self._graph.add_edge(
                    f"factor:{pfid}", f"factor:{fid}",
                    edge_type="mutation",
                )
        # 从 narrative_committed 建叙事节点
        for event in self.event_log.query("narrative_committed"):
            p = event.payload
            self._graph.add_node(
                f"narrative:{p['hid']}",
                node_type=NodeType.NARRATIVE.value,
            )
        # 从 agent_trace 建 LLM 调用节点
        for event in self.event_log.query("agent_trace"):
            p = event.payload
            role = p.get("agent_role", "unknown")
            key = f"llm:{role}:{p.get('prompt_hash', '')}"
            self._graph.add_node(
                key, node_type=NodeType.LLM_CALL.value, role=role)

    def add_node(self, node_type: NodeType, node_id: str,
                 parent_ids: List[str] = None,
                 metadata: Dict = None) -> None:
        key = f"{node_type.value}:{node_id}"
        self._graph.add_node(key, node_type=node_type.value,
                             **(metadata or {}))
        for pid in parent_ids or []:
            self._graph.add_edge(pid, key)

    def get_ancestors(self, factor_id: str) -> List[LineageNode]:
        """追溯因子的完整祖先链。"""
        key = f"factor:{factor_id}"
        if key not in self._graph:
            return []
        ancestors = nx.ancestors(self._graph, key)
        return [
            LineageNode(
                node_type=NodeType(self._graph.nodes[a]["node_type"]),
                node_id=a.split(":", 1)[1] if ":" in a else a,
                metadata=dict(self._graph.nodes[a]),
            )
            for a in ancestors
        ]

    def get_descendants(self, node_type: NodeType,
                        node_id: str) -> List[LineageNode]:
        key = f"{node_type.value}:{node_id}"
        if key not in self._graph:
            return []
        descendants = nx.descendants(self._graph, key)
        return [
            LineageNode(
                node_type=NodeType(self._graph.nodes[d]["node_type"]),
                node_id=d.split(":", 1)[1] if ":" in d else d,
                metadata=dict(self._graph.nodes[d]),
            )
            for d in descendants
        ]

    def size(self) -> int:
        return self._graph.number_of_nodes()