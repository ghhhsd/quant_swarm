"""
分析师 Agent：技术面 / 基本面。
每个分析师独立 LLM 调用，输出结构化报告。
"""
from dataclasses import dataclass
from typing import Dict, Any

from quant_swarm.main_tier.l2_agents.base_agent import BaseAgent
from quant_swarm.main_tier.l2_agents.schema import ANALYST_REPORT_SCHEMA, kernel_schema
from quant_swarm.main_tier.l1_favor.narrative import Narrative


@dataclass
class AnalystReport:
    analyst: str
    view: str
    confidence: float
    evidence: list
    llm_call_hash: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "analyst": self.analyst,
            "view": self.view,
            "confidence": self.confidence,
            "evidence": self.evidence,
        }


class AnalystAgent(BaseAgent):
    """分析师 Agent（technical / fundamental 共用）。"""

    role = "analyst"
    max_tokens = 512

    def __init__(self, llm, governance, specialty: str):
        super().__init__(llm, governance)
        self.specialty = specialty  # "technical" / "fundamental"
        self.role = f"analyst_{specialty}"

    def run(self, narrative: Narrative) -> AnalystReport:
        prompt = self._build_prompt(narrative)
        # v5.6 B-5：内核 schema 剔除代码注入的 analyst 字段。
        record = self._call_llm(
            prompt, temperature=0.5,
            schema=kernel_schema(ANALYST_REPORT_SCHEMA, "analyst"))
        obj = self._parse_json_output(
            record.output, ANALYST_REPORT_SCHEMA,
            inject={"analyst": self.specialty},
        )
        return AnalystReport(
            analyst=self.specialty,
            view=obj["view"],
            confidence=float(obj["confidence"]),
            evidence=obj["evidence"],
            llm_call_hash=record.content_hash(),
        )

    def _build_prompt(self, narrative: Narrative) -> str:
        return (
            f"你是{self.specialty}分析师。请评估以下 Alpha 假设：\n"
            f"假设：{narrative.economic_logic}\n"
            f"机制族：{narrative.mechanism_family}\n"
            f"可证伪条件：{narrative.falsifiable_statement}\n"
            f"请输出 JSON：{{view, confidence, evidence}}"
        )