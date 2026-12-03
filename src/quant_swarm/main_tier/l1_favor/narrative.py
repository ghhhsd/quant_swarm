"""
叙事结构与哈希预承诺（v3.1 修正③核心）。
"""
from dataclasses import dataclass, asdict, field
from enum import Enum
from typing import List, Optional, Dict, Any
import hashlib
import json

from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import NARRATIVE_COMMITTED

class Direction(str, Enum):
    LONG = "long"
    SHORT = "short"
    NEUTRAL = "neutral"


class DecayPattern(str, Enum):
    PERSISTENT = "persistent"
    FAST_DECAY = "fast_decay"
    REGIME_DEPENDENT = "regime_dependent"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Narrative:
    """叙事预承诺。"""
    hid: str
    mechanism_family: str
    direction: Direction
    conditions: List[str]
    decay: DecayPattern
    economic_logic: str
    falsifiable_statement: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "hid": self.hid,
            "mechanism_family": self.mechanism_family,
            "direction": self.direction.value,
            "conditions": list(self.conditions),
            "decay": self.decay.value,
            "economic_logic": self.economic_logic,
            "falsifiable_statement": self.falsifiable_statement,
        }

    def content_hash(self) -> str:
        return hashlib.sha256(
            json.dumps(self.to_dict(), sort_keys=True,
                       ensure_ascii=False).encode()
        ).hexdigest()


@dataclass
class NarrativeCommitment:
    """叙事提交凭据。"""
    narrative: Narrative
    hash: str
    commit_event_hash: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "narrative": self.narrative.to_dict(),
            "hash": self.hash,
            "commit_event_hash": self.commit_event_hash,
        }


class NarrativeCommitter:
    """叙事预承诺器。"""

    def __init__(self, event_log: Optional[EventLog] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self._committed: Dict[str, NarrativeCommitment] = {}

    def commit(self, narrative: Narrative) -> NarrativeCommitment:
        if narrative.hid in self._committed:
            raise ValueError(
                f"叙事已 commit（hid={narrative.hid}），禁止二次 commit"
            )
        n_hash = narrative.content_hash()
        ev = self.event_log.append(NARRATIVE_COMMITTED, {
            "hid": narrative.hid,
            "narrative_hash": n_hash,
            "narrative": narrative.to_dict(),
        })
        commitment = NarrativeCommitment(
            narrative=narrative,
            hash=n_hash,
            commit_event_hash=ev.content_hash,
        )
        self._committed[narrative.hid] = commitment
        return commitment

    def get(self, hid: str) -> Optional[NarrativeCommitment]:
        return self._committed.get(hid)

    def is_committed(self, hid: str) -> bool:
        return hid in self._committed