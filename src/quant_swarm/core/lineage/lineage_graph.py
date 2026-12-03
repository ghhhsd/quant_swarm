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

from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG


class NodeType(str, Enum):
    """血统节点类型。"""
    SKILL_CALL = "skill_call"
    TOOL_CALL = "tool_call"
    LLM_CALL = "llm_call"
    FACTOR = "factor"
    NARRATIVE = "narrative"
    ABLATION = "ablation"
    SHADOW = "shadow"
    PROMOTION = "promotion"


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

    # 本投影消费的事件类型（仅作过滤集，回放顺序由日志物理顺序决定）
    _RELEVANT_EVENTS = frozenset({
        "tree_node_added", "narrative_committed", "narrative_proposed",
        "agent_trace", "factor_state_transition", "ablation_done",
        "shadow_started", "shadow_ended", "promoted",
    })

    def rebuild(self) -> None:
        """从事件流重建（按 append 的物理因果顺序回放全部血统事件）。

        P0 修复：旧实现按事件类型分组回放，边的建立与状态覆盖会错序。
        """
        self._graph = nx.DiGraph()
        for event in self.event_log.get_events():
            if event.event_type in self._RELEVANT_EVENTS:
                self.apply_event(event)

    def apply_event(self, event) -> None:
        """增量投影单个事件，供运行期新事件即时入图。"""
        p = event.payload
        etype = event.event_type

        if etype == "tree_node_added":
            fid = p["fid"]
            self._graph.add_node(
                f"factor:{fid}", node_type=NodeType.FACTOR.value,
                family=p.get("family", "other"),
                expression=p.get("expression", ""),
            )
            for pfid in p.get("parent_fids", []):
                self._graph.add_edge(
                    f"factor:{pfid}", f"factor:{fid}", edge_type="mutation",
                )
            return

        if etype in ("narrative_committed", "narrative_proposed"):
            hid = p.get("hid", p.get("narrative_hash", ""))
            if hid:
                self._graph.add_node(
                    f"narrative:{hid}", node_type=NodeType.NARRATIVE.value,
                    narrative_hash=p.get("narrative_hash", ""),
                )
            return

        if etype == "agent_trace":
            role = p.get("agent_role", "unknown")
            key = f"llm:{role}:{p.get('prompt_hash', '')}"
            self._graph.add_node(
                key, node_type=NodeType.LLM_CALL.value, role=role)
            return

        fid = p.get("fid", p.get("hid", ""))
        if not fid:
            return
        factor_key = f"factor:{fid}"
        if factor_key not in self._graph:
            self._graph.add_node(
                factor_key, node_type=NodeType.FACTOR.value,
                family=(p.get("lineage", {}) or {}).get("family", "other"),
            )

        if etype == "factor_state_transition":
            self._graph.nodes[factor_key]["state"] = p.get("to_state", "")
        elif etype == "ablation_done":
            result = p.get("result") if isinstance(p.get("result"), dict) else p
            key = f"ablation:{fid}"
            self._graph.add_node(
                key, node_type=NodeType.ABLATION.value,
                robust=bool(result.get("robust", False)),
                skipped=bool(result.get("skipped", False)),
            )
            self._graph.add_edge(factor_key, key, edge_type="ablation")
        elif etype in ("shadow_started", "shadow_ended"):
            key = f"shadow:{fid}"
            self._graph.add_node(
                key, node_type=NodeType.SHADOW.value,
                started_at=p.get("started_at", ""),
                ends_at=p.get("ends_at", ""),
                threshold=p.get("threshold", 0.0),
            )
            self._graph.add_edge(factor_key, key, edge_type="shadow")
        elif etype == "promoted":
            key = f"promotion:{fid}"
            self._graph.add_node(
                key, node_type=NodeType.PROMOTION.value,
                round_idx=p.get("round_idx"),
                expression=p.get("expression", ""),
            )
            self._graph.add_edge(factor_key, key, edge_type="promotion")
            lineage = p.get("lineage", {}) or {}
            narrative_hash = lineage.get("narrative_hash", "")
            if narrative_hash:
                narrative_key = f"narrative:{narrative_hash}"
                self._graph.add_node(
                    narrative_key, node_type=NodeType.NARRATIVE.value,
                    narrative_hash=narrative_hash,
                )
                self._graph.add_edge(narrative_key, key, edge_type="narrative")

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