"""
机制模板开放集声明。
"""
from dataclasses import dataclass
from typing import Optional

from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import NOVEL_MECHANISM_DECLARED

KNOWN_MECHANISM_FAMILIES = [
    "momentum", "value", "volatility", "liquidity",
    "behavioral", "microstructure", "cross_asset",
]


@dataclass(frozen=True)
class MechanismDeclaration:
    """机制声明。"""
    mechanism_family: str
    failure_precondition: str
    economic_rationale: str
    is_novel_mechanism: bool = False

    def __post_init__(self):
        is_novel = self.mechanism_family not in KNOWN_MECHANISM_FAMILIES
        object.__setattr__(self, "is_novel_mechanism", is_novel)

    def to_dict(self):
        return {
            "mechanism_family": self.mechanism_family,
            "failure_precondition": self.failure_precondition,
            "economic_rationale": self.economic_rationale,
            "is_novel_mechanism": self.is_novel_mechanism,
        }


class MechanismValidator:
    """机制声明校验器。"""

    def __init__(self, event_log: Optional[EventLog] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG

    def validate(self, declaration: MechanismDeclaration) -> tuple:
        if not declaration.mechanism_family or not declaration.mechanism_family.strip():
            return False, "mechanism_family 不能为空"
        if not declaration.failure_precondition or \
           not declaration.failure_precondition.strip():
            return False, "failure_precondition 不能为空（必须先声明失效前提）"
        if not declaration.economic_rationale or \
           not declaration.economic_rationale.strip():
            return False, "economic_rationale 不能为空"

        if declaration.is_novel_mechanism:
            self.event_log.append(NOVEL_MECHANISM_DECLARED, {
                "mechanism_family": declaration.mechanism_family,
                "failure_precondition": declaration.failure_precondition,
                "note": "新机制声明，待人工评审是否纳入已知族",
            })
        return True, "ok"

    @staticmethod
    def suggest_family(free_text: str) -> str:
        text = free_text.lower()
        mapping = {
            "momentum": ["动量", "趋势", "延续", "momentum"],
            "value": ["价值", "估值", "回归", "value"],
            "volatility": ["波动", "风险", "volatility"],
            "liquidity": ["流动性", "换手", "liquidity"],
            "behavioral": ["行为", "情绪", "过度反应", "behavioral"],
            "microstructure": ["微观", "订单", "价差", "microstructure"],
            "cross_asset": ["跨资产", "传导", "联动", "cross"],
        }
        for family, keywords in mapping.items():
            if any(kw in text for kw in keywords):
                return family
        return "其他"