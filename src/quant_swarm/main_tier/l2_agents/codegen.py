"""
策略研究员编码 Agent。

关键变更：
- 旧接口：`run(favor: FavorResult, debate_summary)` —— 依赖 L1 的"通过状态"
- 新接口：`run(narrative, commitment, debate_summary)` —— 只依赖叙事 + 承诺

硬约束：
- 必须已有 `narrative_commitment`（叙事预承诺）
- LLM 输出必须通过 AST 白名单
"""
from dataclasses import dataclass
from typing import Dict, Any, List

from main_tier.l2_agents.base_agent import BaseAgent, AgentFailure
from main_tier.l2_agents.schema import CODEGEN_REPORT_SCHEMA
from main_tier.l1_favor.narrative import Narrative, NarrativeCommitment
from main_tier.l1_favor.failure import FailureType
from core.dsl import check_ast, ALLOWED_FIELDS


@dataclass
class CodegenReport:
    hid: str
    expression: str
    family: str
    rationale: str
    ast_depth: int
    narrative_hash: str
    llm_call_hashes: List[str]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "hid": self.hid,
            "expression": self.expression,
            "family": self.family,
            "rationale": self.rationale,
            "ast_depth": self.ast_depth,
            "narrative_hash": self.narrative_hash,
            "llm_call_hashes": self.llm_call_hashes,
        }


class CodegenAgent(BaseAgent):
    """策略研究员编码 Agent。"""

    role = "codegen"
    max_tokens = 512
    default_temperature = 0.3

    def run(self,
            narrative: Narrative,
            narrative_commitment: NarrativeCommitment,
            debate_summary) -> CodegenReport:
        """
        编码。

        前置条件：
        - narrative 由 NarrativeGate 产出
        - narrative_commitment 由 NarrativeGate 产出
        """
        # 硬约束 1：必须已有叙事预承诺
        if narrative_commitment is None:
            raise AgentFailure(
                FailureType.LOGIC,
                "叙事未预承诺：L2 拒绝处理未哈希锁定的假设",
            )

        # 硬约束 2：hid 一致
        if narrative_commitment.narrative.hid != narrative.hid:
            raise AgentFailure(
                FailureType.LOGIC,
                f"commitment.hid != narrative.hid",
            )

        # 硬约束 3：辩论至少 1 轮
        if debate_summary.n_rounds < 1:
            raise AgentFailure(FailureType.LOGIC, "辩论轮数为 0，无法编码")

        prompt = self._build_prompt(narrative, debate_summary)
        record = self._call_llm(prompt, temperature=self.default_temperature)
        obj = self._parse_json_output(record.output, CODEGEN_REPORT_SCHEMA)

        # 编码后必须过 AST 检查
        dsl_result = check_ast(obj["expression"], ALLOWED_FIELDS)
        if not dsl_result.ok:
            raise AgentFailure(
                FailureType.SYNTAX,
                f"LLM 生成的表达式未通过 AST 白名单: {dsl_result.reason}",
            )

        return CodegenReport(
            hid=narrative.hid,
            expression=obj["expression"],
            family=obj.get("family", narrative.mechanism_family),
            rationale=obj["rationale"],
            ast_depth=dsl_result.max_depth,
            narrative_hash=narrative_commitment.hash,
            llm_call_hashes=self.call_hashes(),
        )

    def _build_prompt(self, narrative: Narrative, debate_summary) -> str:
        bull = "\n".join(f"- {p}" for p in debate_summary.bull_points[-2:])
        bear = "\n".join(f"- {p}" for p in debate_summary.bear_points[-2:])
        return (
            f"你是量化策略研究员。基于以下信息生成一个受限 DSL 因子表达式：\n"
            f"假设：{narrative.economic_logic}\n"
            f"机制族：{narrative.mechanism_family}\n"
            f"可证伪条件：{narrative.falsifiable_statement}\n"
            f"辩论共识（分歧度 {debate_summary.final_divergence:.2f}）：\n"
            f"多头观点：\n{bull}\n"
            f"空头观点：\n{bear}\n"
            f"可用字段：returns/close/volume/turnover/pe_ratio/market_cap\n"
            f"可用函数：ts_mean/ts_std/ts_sum/ts_max/ts_min/ts_rank/"
            f"abs/log/sqrt/sign/clip/rank/zscore\n"
            f"请输出 JSON：{{expression, family, rationale}}"
        )