"""
策略研究员编码 Agent。

设计要点：
1. 接收已通过 L1 的叙事预承诺，拒绝未哈希锁定的假设。
2. LLM 输出必须是受限 DSL 表达式，经 AST 检查后才能进沙箱。
3. 与 L1 semantic_probe 异构：codegen client 与 semantic_probe client 应不同源/不同温度。
4. 输出结构化报告，含 narrative_hash + 所有 LLM 调用哈希，供 L6 内容哈希。
5. v3.2：接口改为 run(narrative, commitment, debate)，只依赖数据对象。
"""
from dataclasses import dataclass
from typing import Dict, Any, List, Optional, Tuple

from qagents.l2_agents.base_agent import BaseAgent, AgentFailure
from qagents.l2_agents.schema import CODEGEN_REPORT_SCHEMA, kernel_schema
from qagents.l1_favor.narrative import Narrative, NarrativeCommitment
from qkernel.failure import FailureType
from qkernel.dsl.ast_layer import check_ast  # 默认 allowed_fields 已含 EXTENDED_ALLOWED_FIELDS
from qkernel.dsl import dsl_contract_text  # Q96：符号全集单一真相源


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
    """
    策略研究员：把假设 + 辩论结论编码成受限 DSL 表达式。
    温度略低（0.3），鼓励确定性输出；与辩手（0.8）形成对比。
    """

    role = "codegen"
    # Q95 取证：真机 JSON 输出在 512 token 处被截断（"Unterminated string at
    # column 13"）。1024 给结构化输出留足预算；STUB/短输出零行为变更。
    max_tokens = 1024
    default_temperature = 0.3
    # Q96 为 1 次；Q133 真机取证（bid_ask_spread_quantile 两次回灌后仍臆造）
    # 提至 2 次纠错重试（总计最多 3 次调用），每行回灌累积被拒历史与非法字段。
    repair_attempts = 2

    def _system_contract(self, schema=None) -> str:
        """Q96：schema 字段约束 + DSL 符号全集都注入 system 层（最高优先级）。

        约束不再只写在 user prompt 的自然语言里——那正是真机模型越界的根因。
        DSL 文本由 qkernel.dsl.dsl_contract_text() 单一真相源生成，与 AST
        校验器接受的符号集恒等；排序固定不破坏请求指纹/replay 幂等。
        """
        return super()._system_contract(schema) + "\n" + dsl_contract_text()

    def run(self,
            narrative: Narrative,
            narrative_commitment: NarrativeCommitment,
            debate_summary,
            coding_plan=None) -> CodegenReport:
        """
        编码。

        前置条件：
        - narrative 由 NarrativeGate 产出
        - narrative_commitment 由 NarrativeGate 产出
        - coding_plan（可选）：v5.6 B-2 PlanGate 前馈的结构化 CodingPlan。
          传入后其内容进入 prompt，计划真正约束编码；不传则行为兼容旧版。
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
                f"commitment.hid ({narrative_commitment.narrative.hid}) "
                f"!= narrative.hid ({narrative.hid})",
            )

        # 硬约束 3：辩论至少 1 轮
        if debate_summary.n_rounds < 1:
            raise AgentFailure(FailureType.LOGIC, "辩论轮数为 0，无法编码")

        prompt = self._build_prompt(narrative, debate_summary, coding_plan)
        # v5.6 B-5：codegen 的 required 仅 expression/rationale（其余代码注入）。
        record = self._call_llm(
            prompt, temperature=self.default_temperature,
            schema=CODEGEN_REPORT_SCHEMA)
        obj = self._parse_json_output(record.output, CODEGEN_REPORT_SCHEMA)

        # 编码后必须过 AST 检查
        dsl_result = check_ast(obj["expression"])
        # Q96/Q133 纠错闭环：AST 拒绝时把具体原因 + 完整符号清单 + 被拒历史
        # 回灌模型，最多纠错 repair_attempts 次。真机取证 4/9 因子因臆造符号
        # （diff / ts_zscore / Skew_24m / bid_ask_spread_quantile）挂掉；
        # STUB 后端首次必产出合法表达式，本分支不触发，replay 幂等零影响。
        tried: List[Tuple[str, str]] = []
        attempts_left = self.repair_attempts
        while not dsl_result.ok:
            if attempts_left <= 0:
                # 重试耗尽仍失败：保留最终失败原因（含最后一次尝试，便于审计定位）。
                raise AgentFailure(
                    FailureType.SYNTAX,
                    f"LLM 生成的表达式未通过 AST 白名单（重试后仍失败）: "
                    f"{dsl_result.reason}",
                )
            tried.append((obj["expression"], dsl_result.reason))
            feedback_prompt = self._repair_prompt(
                prompt, obj["expression"], dsl_result.reason,
                history=tried[:-1])
            repair_record = self._call_llm(
                feedback_prompt, temperature=self.default_temperature,
                schema=CODEGEN_REPORT_SCHEMA)
            obj = self._parse_json_output(
                repair_record.output, CODEGEN_REPORT_SCHEMA)
            dsl_result = check_ast(obj["expression"])
            attempts_left -= 1

        return CodegenReport(
            hid=narrative.hid,
            expression=obj["expression"],
            family=obj.get("family", narrative.mechanism_family),
            rationale=obj["rationale"],
            ast_depth=dsl_result.max_depth,
            narrative_hash=narrative_commitment.hash,
            llm_call_hashes=self.call_hashes(),
        )

    @staticmethod
    def _repair_prompt(original: str, bad_expr: str, reason: str,
                       history: Optional[List[Tuple[str, str]]] = None) -> str:
        """构造纠错 prompt：明确错误 + 完整合法符号 + 点名非法字段 + 累积历史。"""
        import re
        match = (
            re.search(r"未声明字段:\s*([A-Za-z_][A-Za-z0-9_]*)", reason)
            or re.search(r"未授权函数\s+([A-Za-z_][A-Za-z0-9_]*)", reason)
        )
        banned = ""
        if match:
            banned = (
                f"\n被拒符号 `{match.group(1)}` 不在合法清单中；"
                f"禁止使用与其相似的自造字段名或函数名，"
                f"请从上方清单逐字复制合法字段或函数。\n"
            )
        tried = ""
        if history:
            rows = "\n".join(
                f"- 第 {i + 1} 次被拒：`{expr}` → {why}"
                for i, (expr, why) in enumerate(history))
            tried = f"\n【此前已被拒绝的尝试，请勿重复】\n{rows}\n"
        return (
            f"{original}\n\n"
            f"【上一次输出被拒绝，请修正】\n"
            f"你上次给出的表达式 `{bad_expr}` 未通过校验，原因：{reason}\n"
            f"{dsl_contract_text()}\n"
            f"特别提醒：{reason}；不得以『上游称 observable』『未被禁止』"
            f"『任务需要』为由保留被拒符号，清单外没有例外。{banned}{tried}"
            f"请仅用上表符号重写表达式，输出同样的 JSON（expression/family/"
            f"rationale），不要重复上次的错误。"
        )

    def _build_prompt(self, narrative: Narrative, debate_summary,
                      coding_plan=None) -> str:
        bull = "\n".join(f"- {p}" for p in debate_summary.bull_points[-2:])
        bear = "\n".join(f"- {p}" for p in debate_summary.bear_points[-2:])
        # v5.6 B-2：PlanGate 前馈。计划字段进入 prompt 才叫"前馈控制"；
        # 生成了却没人读的中间产物（旧行为）禁止保留。
        plan_block = ""
        if coding_plan is not None:
            plan_block = (
                f"\n【编码前结构化计划（必须遵守）】\n"
                f"目标函数：{', '.join(coding_plan.target_functions)}\n"
                f"目标字段：{', '.join(coding_plan.target_fields)}\n"
                f"预期方向：{coding_plan.expected_direction}\n"
                f"不做什么：{', '.join(coding_plan.out_of_scope)}\n"
                f"计划依据：{coding_plan.rationale}\n"
            )
        return (
            f"你是量化策略研究员。基于以下信息生成一个受限 DSL 因子表达式：\n"
            f"假设：{narrative.economic_logic}\n"
            f"机制族：{narrative.mechanism_family}\n"
            f"可证伪条件：{narrative.falsifiable_statement}\n"
            f"辩论共识（分歧度 {debate_summary.final_divergence:.2f}）：\n"
            f"多头观点：\n{bull}\n"
            f"空头观点：\n{bear}\n"
            f"{plan_block}"
            f"合法符号以 system 契约中的『受限 DSL 合法符号全集』为准，"
            f"不得使用清单外的函数或字段。\n"
            f"请输出 JSON：{{expression, family, rationale}}"
        )