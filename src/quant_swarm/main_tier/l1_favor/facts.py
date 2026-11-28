"""
非 LLM 事实校验（v3.1 精确化核心）。
"""
from dataclasses import dataclass
from typing import Dict, Set
import ast
import re

from main_tier.l1_favor.narrative import Narrative, Direction
from core.data import DATA_CONTRACT
from core.dsl.functions import ALLOWED_FUNCS


@dataclass
class FactCheckResult:
    ok: bool
    constraint: str
    reason: str


ECONOMIC_PRIORS = {
    "momentum": {
        "allowed": {Direction.LONG, Direction.NEUTRAL},
        "forbidden": {Direction.SHORT},
        "note": "动量族通常正向下期收益，声明负向需额外论证",
    },
    "value": {
        "allowed": {Direction.LONG, Direction.NEUTRAL},
        "forbidden": {Direction.SHORT},
        "note": "价值族通常正向下期收益，声明负向需额外论证",
    },
    "volatility": {
        "allowed": {Direction.SHORT, Direction.NEUTRAL},
        "forbidden": {Direction.LONG},
        "note": "低波动溢价通常表现为波动负向",
    },
    "liquidity": {
        "allowed": {Direction.SHORT, Direction.NEUTRAL},
        "forbidden": {Direction.LONG},
        "note": "流动性溢价通常表现为换手负向",
    },
    "fundamental": {
        "allowed": {Direction.LONG, Direction.NEUTRAL},
        "forbidden": {Direction.SHORT},
        "note": "质量/成长族通常正向下期收益，声明负向需额外论证",
    },
    "capital_flow": {
        "allowed": {Direction.LONG, Direction.NEUTRAL},
        "forbidden": {Direction.SHORT},
        "note": "资金流入族通常正向下期收益，声明负向需额外论证",
    },
    "other": {
        "allowed": {Direction.LONG, Direction.SHORT, Direction.NEUTRAL},
        "forbidden": set(),
        "note": "未分类机制无先验约束",
    },
}


class FactChecker:
    """非 LLM 事实校验器。"""

    def __init__(self, data_contract: Dict[str, str] = None,
                 allowed_funcs: Set[str] = None):
        self.data_contract = data_contract or DATA_CONTRACT
        self.allowed_funcs = allowed_funcs or ALLOWED_FUNCS

    def check_data_observability(self, narrative: Narrative,
                                 code: str) -> FactCheckResult:
        try:
            tree = ast.parse(code, mode="eval")
        except SyntaxError as e:
            return FactCheckResult(False, "data_observability",
                                   f"语法错误: {e}")

        used_fields = set()
        used_windows = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id in self.data_contract:
                used_fields.add(node.id)
            if isinstance(node, ast.Constant) and isinstance(node.value, int):
                if node.value > 10:
                    used_windows.append(node.value)

        if not used_fields:
            return FactCheckResult(
                False, "data_observability",
                "表达式未引用任何数据契约内字段",
            )
        if used_windows and max(used_windows) > 500:
            return FactCheckResult(
                False, "data_observability",
                f"窗口参数 {max(used_windows)} 超过合理上限 500",
            )
        return FactCheckResult(True, "data_observability", "ok")

    def check_economic_prior(self, narrative: Narrative) -> FactCheckResult:
        family = narrative.mechanism_family
        prior = ECONOMIC_PRIORS.get(family)
        if prior is None:
            return FactCheckResult(False, "economic_prior",
                                   f"未知机制族: {family}")
        if narrative.direction in prior["forbidden"]:
            return FactCheckResult(
                False, "economic_prior",
                f"机制族 {family} 声明方向 {narrative.direction.value} "
                f"与先验冲突（{prior['note']}）",
            )
        return FactCheckResult(True, "economic_prior", "ok")

    def check_mechanism_alignment(self, narrative: Narrative,
                                  code: str) -> FactCheckResult:
        family_keywords = {
            "momentum": {"returns", "close"},
            "value": {"pe_ratio", "pb_ratio", "ps_ratio", "ev_ebitda",
                      "dividend_yield"},
            "volatility": {"returns", "close"},
            "liquidity": {"turnover", "volume"},
            "fundamental": {"roe", "gross_margin", "yoy_revenue_growth"},
            "capital_flow": {"northbound_net_flow", "main_net_inflow"},
            "other": set(),
        }
        required = family_keywords.get(narrative.mechanism_family, set())
        if not required:
            return FactCheckResult(True, "mechanism_alignment", "无约束")
        tokens = set(re.findall(r"[a-zA-Z_]+", code))
        if not (tokens & required):
            return FactCheckResult(
                False, "mechanism_alignment",
                f"机制族 {narrative.mechanism_family} 要求使用 {required}，"
                f"但表达式未出现对应字段",
            )
        return FactCheckResult(True, "mechanism_alignment", "ok")

    def check_all(self, narrative: Narrative,
                  code: str) -> list:
        return [
            self.check_data_observability(narrative, code),
            self.check_economic_prior(narrative),
            self.check_mechanism_alignment(narrative, code),
        ]