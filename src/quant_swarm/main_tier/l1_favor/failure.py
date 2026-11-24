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
    # v6.1：工具基础设施故障（外部行情超时 / 熔断 / 返回不合 schema）。
    # 它没有构成一次真实试验，不产生 N 计数，与"结果性拒绝"严格分开。
    TOOL_INFRA = "tool_infra"


HEAL_STRATEGY = {
    FailureType.SYNTAX: "retry_codegen",
    FailureType.LOGIC: "backtrack_hypothesis",
    FailureType.DATA: "fix_data_contract",
    FailureType.BACKTEST: "reduce_complexity",
    FailureType.GATE_REJECTED: "record_negative",
    FailureType.TOOL_INFRA: "retry_tool_with_backoff",
}

RETRYABLE = {
    FailureType.SYNTAX: True,
    FailureType.LOGIC: True,
    FailureType.DATA: True,
    FailureType.BACKTEST: True,
    FailureType.GATE_REJECTED: False,
    FailureType.TOOL_INFRA: True,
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