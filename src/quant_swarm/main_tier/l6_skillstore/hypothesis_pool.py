"""
假设池（v3.7 P1：借鉴 QuantaAlpha 的轨迹段复用）。

关键设计：
1. 独立于因子池。当一个因子因编码失败被拒，但它的叙事通过了
   L1 叙事门，就把叙事存入假设池。
2. 后续演化时，可以从假设池取叙事，重新编码。
3. 假设池的条目有"复用次数"和"最后一次复用时间"。
4. 从事件流重建（与 v3.6 持久化方案一致）。

为什么需要：
- 当前 ElitePool 复用"因子整体"。如果一个因子的"假设"很好但
  "编码"差，它不会进精英池，假设就丢了。
- 假设池单独存"叙事"，让好的假设可以被重新编码。
"""
from dataclasses import dataclass, field
from typing import List, Optional, Dict
import time

from quant_swarm.main_tier.l1_favor.narrative import (
    Narrative, NarrativeCommitment,
)
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import HYPOTHESIS_POOL_ADDED, HYPOTHESIS_POOL_EVICTED, HYPOTHESIS_POOL_TAKEN

@dataclass
class HypothesisEntry:
    """假设池条目。"""
    hid: str
    narrative: Narrative
    narrative_hash: str
    source_fid: str              # 原因子 ID（编码失败的那个）
    failure_reason: str          # 原编码失败原因
    reuse_count: int = 0
    last_reused_at: Optional[float] = None
    created_at: float = field(default_factory=time.time)


class HypothesisPool:
    """
    假设池。

    用法：
        pool = HypothesisPool()
        pool.add(narrative, commitment, source_fid="f_001",
                 failure_reason="SYNTAX")
        # 后续从池中取
        entry = pool.take_best()
    """

    def __init__(self, max_size: int = 100,
                 event_log: Optional[EventLog] = None):
        self.max_size = max_size
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self._entries: Dict[str, HypothesisEntry] = {}
        # 从事件流重建（v3.6 持久化方案）
        self._rebuild_from_event_log()

    def _rebuild_from_event_log(self) -> None:
        """从事件流重建假设池。"""
        for event in self.event_log.query("hypothesis_pool_added"):
            payload = event.payload
            # 从事件流恢复叙事
            from quant_swarm.main_tier.l1_favor.narrative import Direction, DecayPattern
            narrative = Narrative(
                hid=payload["hid"],
                mechanism_family=payload["mechanism_family"],
                direction=Direction(payload["direction"]),
                conditions=payload["conditions"],
                decay=DecayPattern(payload["decay"]),
                economic_logic=payload["economic_logic"],
                falsifiable_statement=payload["falsifiable_statement"],
            )
            self._entries[payload["hid"]] = HypothesisEntry(
                hid=payload["hid"],
                narrative=narrative,
                narrative_hash=payload["narrative_hash"],
                source_fid=payload["source_fid"],
                failure_reason=payload["failure_reason"],
                created_at=event.timestamp,
            )

    def add(self, narrative: Narrative,
            commitment: NarrativeCommitment,
            source_fid: str,
            failure_reason: str) -> Optional[HypothesisEntry]:
        """
        添加假设到池。

        去重：如果同一 narrative_hash 已存在，不重复添加。
        容量：超过 max_size 时，淘汰最久未复用的。
        """
        # 去重
        for entry in self._entries.values():
            if entry.narrative_hash == commitment.hash:
                return None

        # 容量控制
        if len(self._entries) >= self.max_size:
            self._evict_least_reused()

        entry = HypothesisEntry(
            hid=narrative.hid,
            narrative=narrative,
            narrative_hash=commitment.hash,
            source_fid=source_fid,
            failure_reason=failure_reason,
        )
        self._entries[narrative.hid] = entry

        self.event_log.append(HYPOTHESIS_POOL_ADDED, {
            "hid": narrative.hid,
            "narrative_hash": commitment.hash,
            "source_fid": source_fid,
            "failure_reason": failure_reason,
            "mechanism_family": narrative.mechanism_family,
            "direction": narrative.direction.value,
            "conditions": narrative.conditions,
            "decay": narrative.decay.value,
            "economic_logic": narrative.economic_logic,
            "falsifiable_statement": narrative.falsifiable_statement,
        })
        return entry

    def _evict_least_reused(self) -> None:
        """淘汰最久未复用的条目。"""
        if not self._entries:
            return
        # 排序：reuse_count 升序，last_reused_at 升序
        candidates = sorted(
            self._entries.values(),
            key=lambda e: (e.reuse_count, e.last_reused_at or 0),
        )
        evicted = candidates[0]
        del self._entries[evicted.hid]
        self.event_log.append(HYPOTHESIS_POOL_EVICTED, {
            "hid": evicted.hid,
            "reason": "least_reused",
            "reuse_count": evicted.reuse_count,
        })

    def take_best(self) -> Optional[HypothesisEntry]:
        """
        取最优假设（复用次数最少的，让新假设有机会）。

        取用后 reuse_count += 1。
        """
        if not self._entries:
            return None
        # 优先取 reuse_count 最少的
        best = min(self._entries.values(),
                   key=lambda e: e.reuse_count)
        best.reuse_count += 1
        best.last_reused_at = time.time()
        self.event_log.append(HYPOTHESIS_POOL_TAKEN, {
            "hid": best.hid,
            "reuse_count": best.reuse_count,
        })
        return best

    def get(self, hid: str) -> Optional[HypothesisEntry]:
        return self._entries.get(hid)

    def size(self) -> int:
        return len(self._entries)

    def list_all(self) -> List[HypothesisEntry]:
        return list(self._entries.values())

    def stats(self) -> Dict:
        """统计。"""
        if not self._entries:
            return {"size": 0}
        reuse_counts = [e.reuse_count for e in self._entries.values()]
        return {
            "size": len(self._entries),
            "mean_reuse_count": sum(reuse_counts) / len(reuse_counts),
            "max_reuse_count": max(reuse_counts),
            "families": self._family_breakdown(),
        }

    def _family_breakdown(self) -> Dict[str, int]:
        breakdown: Dict[str, int] = {}
        for e in self._entries.values():
            fam = e.narrative.mechanism_family
            breakdown[fam] = breakdown.get(fam, 0) + 1
        return breakdown