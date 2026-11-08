"""
五类 Failure Trace + 自愈分流。
"""
from dataclasses import dataclass
from enum import Enum
from typing import Optional, Dict, Any


class FailureType(str, Enum):
    SYNTAX = "syntax"
    LOGIC = "logic"
    DATA = "data"
    BACKTEST = "backtest"
    GATE_REJECTED = "gate_rejected"


HEAL_STRATEGY = {
    FailureType.SYNTAX: "retry_codegen",
    FailureType.LOGIC: "backtrack_hypothesis",
    FailureType.DATA: "fix_data_contract",
    FailureType.BACKTEST: "reduce_complexity",
    FailureType.GATE_REJECTED: "record_negative",
}

RETRYABLE = {
    FailureType.SYNTAX: True,
    FailureType.LOGIC: True,
    FailureType.DATA: True,
    FailureType.BACKTEST: True,
    FailureType.GATE_REJECTED: False,
}


@dataclass
class FailureTrace:
    """结构化失败轨迹。"""
    hid: str
    failure_type: FailureType
    stage: str
    message: str
    context: Optional[Dict[str, Any]] = None
    heal_strategy: str = ""
    retryable: bool = False

    def __post_init__(self):
        self.heal_strategy = HEAL_STRATEGY[self.failure_type]
        self.retryable = RETRYABLE[self.failure_type]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "hid": self.hid,
            "failure_type": self.failure_type.value,
            "stage": self.stage,
            "message": self.message,
            "context": self.context or {},
            "heal_strategy": self.heal_strategy,
            "retryable": self.retryable,
        }