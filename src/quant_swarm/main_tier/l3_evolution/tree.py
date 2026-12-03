"""
演化树（唯一事实源）。
"""
from dataclasses import dataclass
from typing import Dict, List, Optional
from quant_swarm.main_tier.l3_evolution.factor import Factor
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import TREE_NODE_ADDED

@dataclass
class TreeNode:
    """演化树节点。"""
    factor: Factor
    parent_hashes: List[str]
    generation: int
    event_hash: str = ""

    def to_dict(self):
        return {
            "fid": self.factor.fid,
            "code": self.factor.code,
            "family": self.factor.family,
            "ast_depth": self.factor.ast_depth,
            "parent_fids": list(self.factor.parent_fids),
            "parent_hashes": self.parent_hashes,
            "generation": self.generation,
            "content_hash": self.factor.content_hash(),
        }


class EvolutionTree:
    """演化树。只增不减。"""

    def __init__(self, event_log: Optional[EventLog] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self.nodes: Dict[str, TreeNode] = {}

    def add(self, factor: Factor) -> TreeNode:
        if factor.fid in self.nodes:
            raise ValueError(f"因子 {factor.fid} 已在树中（演化树只增不减）")

        if not factor.parent_fids:
            generation = 0
            parent_hashes = []
        else:
            parent_hashes = []
            for pfid in factor.parent_fids:
                if pfid not in self.nodes:
                    raise ValueError(f"父代 {pfid} 不在树中，无法添加 {factor.fid}")
                parent_hashes.append(self.nodes[pfid].factor.content_hash())
            generation = max(self.nodes[pfid].generation
                             for pfid in factor.parent_fids) + 1

        node = TreeNode(
            factor=factor,
            parent_hashes=parent_hashes,
            generation=generation,
        )
        ev = self.event_log.append(TREE_NODE_ADDED, node.to_dict())
        node.event_hash = ev.content_hash
        self.nodes[factor.fid] = node
        return node

    def get(self, fid: str) -> Optional[TreeNode]:
        return self.nodes.get(fid)

    def get_lineage(self, fid: str) -> List[str]:
        if fid not in self.nodes:
            return []
        chain = []
        cur = fid
        while cur:
            chain.append(cur)
            parents = self.nodes[cur].factor.parent_fids
            cur = parents[0] if parents else None
        return list(reversed(chain))

    def size(self) -> int:
        return len(self.nodes)

    def verify_integrity(self) -> List[str]:
        errors = []
        for fid, node in self.nodes.items():
            for pfid, phash in zip(node.factor.parent_fids, node.parent_hashes):
                if pfid not in self.nodes:
                    errors.append(f"{fid} 的父代 {pfid} 不在树中")
                    continue
                actual_hash = self.nodes[pfid].factor.content_hash()
                if actual_hash != phash:
                    errors.append(
                        f"{fid} 的父代 {pfid} 哈希错配："
                        f"锚定 {phash[:12]}，实际 {actual_hash[:12]}"
                    )
        return errors