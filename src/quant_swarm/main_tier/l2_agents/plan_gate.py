"""
结构化任务规划门（v3.4：借鉴 Harness 的前馈控制）。

在 codegen 编码之前，强制生成结构化计划：
- 目标表达式结构（用什么函数、什么字段、什么窗口）
- 预期行为（方向、衰减、生效条件）
- 边界（不做什么）

计划必须通过 schema 校验，才允许进入 codegen。
"""
from dataclasses import dataclass
from typing import List, Optional
from quant_swarm.main_tier.l2_agents.base_agent import BaseAgent
from quant_swarm.main_tier.l2_agents.schema import PLAN_SCHEMA, kernel_schema
from quant_swarm.main_tier.l1_favor.narrative import Narrative


@dataclass
class CodingPlan:
    target_functions: List[str]    # 计划用的 DSL 函数
    target_fields: List[str]       # 计划用的字段
    expected_direction: str        # "long" / "short"
    out_of_scope: List[str]        # 明确不做什么
    rationale: str                 # 为什么这样计划


class PlanGate(BaseAgent):
    """计划门：codegen 之前的结构化规划。"""

    role = "planner"
    max_tokens = 400
    default_temperature = 0.4

    def run(self, narrative: Narrative, debate_summary) -> CodingPlan:
        prompt = self._build_prompt(narrative, debate_summary)
        record = self._call_llm(
            prompt, temperature=self.default_temperature, schema=PLAN_SCHEMA)
        obj = self._parse_json_output(record.output, PLAN_SCHEMA)
        return CodingPlan(**obj)

    def _build_prompt(self, narrative, debate_summary) -> str:
        return (
            f"你需要在编码前制定结构化计划。\n"
            f"假设：{narrative.economic_logic}\n"
            f"方向：{narrative.direction.value}\n"
            f"辩论分歧度：{debate_summary.final_divergence:.2f}\n"
            f"请输出 JSON：{{target_functions, target_fields, "
            f"expected_direction, out_of_scope, rationale}}"
        )