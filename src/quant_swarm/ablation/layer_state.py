"""
层状态管理（持久化 + 可回退）。
"""
from dataclasses import dataclass, asdict
from enum import Enum
from typing import Dict, List, Optional
import hashlib
import time

from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import LAYER_REGISTERED, LAYER_STATE_TRANSITION

class LayerStatus(str, Enum):
    MAIN = "main"
    CANDIDATE = "candidate"


class TransitionAction(str, Enum):
    PROMOTE = "promote"
    DEMOTE = "demote"
    KEEP_CANDIDATE = "keep_candidate"
    KEEP_MAIN = "keep_main"


@dataclass
class StateTransition:
    """状态转移记录。"""
    layer: str
    from_state: LayerStatus
    to_state: LayerStatus
    action: TransitionAction
    reason: str
    evidence_snapshot: Dict
    idempotency_key: str
    timestamp: float
    event_hash: str = ""

    def to_dict(self) -> Dict:
        return {
            "layer": self.layer,
            "from_state": self.from_state.value,
            "to_state": self.to_state.value,
            "action": self.action.value,
            "reason": self.reason,
            "evidence_snapshot": self.evidence_snapshot,
            "idempotency_key": self.idempotency_key,
            "timestamp": self.timestamp,
            "event_hash": self.event_hash,
        }


class LayerStateRegistry:
    """层状态注册表。"""

    def __init__(self, event_log: Optional[EventLog] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self.current_state: Dict[str, LayerStatus] = {}
        self.history: Dict[str, List[StateTransition]] = {}
        self._idempotency_keys: Dict[str, set] = {}

    def register(self, layer: str, initial_state: LayerStatus) -> None:
        if layer in self.current_state:
            raise ValueError(
                f"层 {layer} 已注册（current={self.current_state[layer]}）")
        self.current_state[layer] = initial_state
        self.history[layer] = []
        self._idempotency_keys[layer] = set()
        self.event_log.append(LAYER_REGISTERED, {
            "layer": layer, "initial_state": initial_state.value,
        })

    def get_state(self, layer: str) -> Optional[LayerStatus]:
        return self.current_state.get(layer)

    def get_history(self, layer: str) -> List[StateTransition]:
        return list(self.history.get(layer, []))

    def transition(self, layer: str, to_state: LayerStatus,
                   action: TransitionAction, reason: str,
                   evidence_snapshot: Dict) -> StateTransition:
        if layer not in self.current_state:
            raise ValueError(f"层 {layer} 未注册，先 register()")
        from_state = self.current_state[layer]

        idem_key = hashlib.sha256(
            f"{layer}|{from_state.value}|{to_state.value}|{reason}".encode()
        ).hexdigest()

        if idem_key in self._idempotency_keys[layer]:
            for t in self.history[layer]:
                if t.idempotency_key == idem_key:
                    return t

        transition = StateTransition(
            layer=layer, from_state=from_state, to_state=to_state,
            action=action, reason=reason,
            evidence_snapshot=evidence_snapshot,
            idempotency_key=idem_key, timestamp=time.time(),
        )
        ev = self.event_log.append(LAYER_STATE_TRANSITION,
                                    transition.to_dict())
        transition.event_hash = ev.content_hash

        self.current_state[layer] = to_state
        self.history[layer].append(transition)
        self._idempotency_keys[layer].add(idem_key)
        return transition

    def get_all_states(self) -> Dict[str, LayerStatus]:
        return dict(self.current_state)

    def verify_history_integrity(self, layer: str) -> List[str]:
        errors = []
        history = self.history.get(layer, [])
        if not history:
            return errors
        for i, t in enumerate(history):
            if i == 0:
                continue
            prev = history[i - 1]
            if t.from_state != prev.to_state:
                errors.append(
                    f"{layer} 第 {i} 条转移 from_state={t.from_state.value} "
                    f"!= 前一条 to_state={prev.to_state.value}"
                )
        if history:
            last = history[-1]
            if self.current_state[layer] != last.to_state:
                errors.append(
                    f"{layer} current_state={self.current_state[layer].value} "
                    f"!= 最后一条 to_state={last.to_state.value}"
                )
        return errors