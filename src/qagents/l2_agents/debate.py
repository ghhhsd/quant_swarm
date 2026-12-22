"""
多空辩论：轮数预算 + 立场分歧收敛判据。

v5.6 批次 B-1 修正（原 P0 语义 bug）：
- 旧判据 `abs(bull.strength - bear.strength)` 把两个**语义相反**的量相减：
  bull.strength 是"看多强度"、bear.strength 是"看空强度"。双方都极强
  （0.9/0.9 = 立场完全对立）时差值为 0，被误判为"收敛"——与直觉和 L7
  评分完全相反。
- 新判据：把双方投影到"同一主张（该因子是否有预测力）"的立场轴：
  bull 立场 = +bull.strength（支持），bear 立场 = -bear.strength（反对）。
  分歧度 = 两者距离的一半 = (bull.strength + bear.strength) / 2。
  双方都强 → 分歧大（不收敛）；双方都弱 → 分歧小（收敛于"无强信号"）。
- `peak_divergence`（全程最大分歧）单独记录，供 L7 评价辩论**质量**，
  与"是否收敛"解耦，消除"越成功收敛、L7 评分越低"的冲突。

轮数上限由 L0 治理层配置提供。
"""
from dataclasses import dataclass, field
from typing import Dict, Any, List, Optional
import uuid

from qagents.l2_agents.base_agent import BaseAgent, AgentFailure
from qagents.l2_agents.schema import (
    DEBATE_TURN_SCHEMA, DEBATE_SUMMARY_SCHEMA, kernel_schema,
    schema_contract_text,
)
from qagents.l1_favor.narrative import Narrative
from qkernel.failure import FailureType
from qledger.events import LLM_CALL_RETRIED


@dataclass
class DebateTurn:
    round_idx: int
    side: str
    argument: str
    strength: float
    rebuttal_target: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "round_idx": self.round_idx,
            "side": self.side,
            "argument": self.argument,
            "strength": self.strength,
            "rebuttal_target": self.rebuttal_target,
        }


def compute_stance_divergence(bull_strength: float,
                              bear_strength: float) -> float:
    """对同一主张的立场分歧度，落在 [0, 1]。

    bull/bear 的 strength 语义相反（看多强度 vs 看空强度），不能相减。
    投影到统一立场轴后，距离的一半即为分歧度：
        bull 立场 = +bull_strength，bear 立场 = -bear_strength
        divergence = (bull_strength + bear_strength) / 2

    双方都极强（0.9/0.9）→ 0.9（高度对立，不收敛）；
    双方都弱（0.05/0.05）→ 0.05（趋于"无强信号"共识，收敛）。
    """
    return (float(bull_strength) + float(bear_strength)) / 2.0


@dataclass
class DebateSummary:
    n_rounds: int
    final_divergence: float
    converged: bool
    bull_points: List[str] = field(default_factory=list)
    bear_points: List[str] = field(default_factory=list)
    turns: List[DebateTurn] = field(default_factory=list)
    llm_call_hashes: List[str] = field(default_factory=list)
    # v5.6 B-1：辩论质量用全程峰值分歧评价，与"是否收敛"解耦。
    peak_divergence: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "n_rounds": self.n_rounds,
            "final_divergence": self.final_divergence,
            "converged": self.converged,
            "bull_points": self.bull_points,
            "bear_points": self.bear_points,
            "peak_divergence": self.peak_divergence,
        }


class DebateAgent(BaseAgent):
    """
    单方辩手（bull 或 bear）。每轮独立调用。
    与另一个辩手共享历史，但各自 LLM 调用。
    """

    role = "debate"
    # Q96 真机取证：bear 在 512 与 1024 两轮都恰好用满预算被截断
    # （output_tokens=512/512、1024/1024，均为 "Unterminated string"）。
    # Q127 真机复测：推理型 qwen 输出 2048 预算里 reasoning_tokens
    # 占 1407，content 仍被 finish_reason=length 截断（9 候选 6 个辩论挂掉）。
    # 4096 给推理 + 结构化论点留足余量；STUB 短输出零行为变更。
    # Q131 真机扫描（4096/6144/8192/12288 四档 × bear/bull 共 24 次，
    # 加 4096 档多轮带历史 12 次 = 36 次全 finish_reason=stop）：
    # completion 峰值 2180（reasoning 峰值 923），4096 已有 1.88× 余量；
    # 更高档位成功率零增益，却按 base_agent.py:195 的
    # len(prompt)//2 + max_tokens 线性放大预算扣减（8192 相对 4096 在
    # 73 次调用上多扣约 299k，直接打穿 200k 单轮预算）。维持 4096。
    max_tokens = 4096
    default_temperature = 0.8  # 辩手温度略高，鼓励不同角度
    # Q133：仅对内核 DefensiveParser 判定的输出格式错误做 1 次同 provider
    # 回灌重试；传输故障/预算不足/两轮皆格式错误均不静默放行。
    format_repair_attempts = 1

    def __init__(self, llm, governance, side: str):
        super().__init__(llm, governance)
        self.side = side  # "bull" / "bear"
        self.role = f"debate_{side}"

    def _new_trace_id(self) -> str:
        return f"{self.role}-r{uuid.uuid4().hex[:8]}"

    @staticmethod
    def _format_repair_prompt(original: str, reason: str,
                              schema: Optional[dict] = None) -> str:
        """把上次输出格式错误原因 + schema 字段约束回灌给同一角色。"""
        contract = schema_contract_text(schema) if schema else ""
        return (
            f"{original}\n\n"
            f"【上一次输出未通过结构化格式校验，请重新生成】\n"
            f"具体原因：{reason}\n"
            f"只输出一个完整的 JSON 对象：不要 Markdown 围栏、推理过程、"
            f"解释文字或尾随标记。字段严格如下：\n{contract}\n"
            f"仅输出 JSON 本身。"
        )

    def run(self, narrative: Narrative, round_idx: int,
            history: List[DebateTurn]) -> DebateTurn:
        prompt = self._build_prompt(narrative, round_idx, history)
        # v5.6 B-5：内核 schema 剔除代码注入的 round_idx / side 字段。
        schema = kernel_schema(DEBATE_TURN_SCHEMA, "round_idx", "side")
        trace_id = self._new_trace_id()
        last_error = ""
        for attempt in range(self.format_repair_attempts + 1):
            cur_prompt = (prompt if attempt == 0 else
                          self._format_repair_prompt(prompt, last_error, schema))
            try:
                record = self._call_llm(
                    cur_prompt, temperature=0.8, schema=schema,
                    trace_id=trace_id)
            except AgentFailure as e:
                if not e.format_error:
                    raise
                if attempt >= self.format_repair_attempts:
                    raise AgentFailure(
                        FailureType.LOGIC,
                        f"{e.message}（格式回灌重试 "
                        f"{self.format_repair_attempts} 次后仍失败）",
                        format_error=True) from e
                last_error = e.message
                retry_trace = self._new_trace_id()
                # 显式留痕：同 provider（冻结路由表按 role 解析，不切源）、
                # 新 trace_id 与首次 trace_id 挂钩，绝不静默 fallback。
                self.gov.event_log.append(LLM_CALL_RETRIED, {
                    "trace_id": retry_trace,
                    "retry_of": trace_id,
                    "role": self.role,
                    "reason": "schema_format_repair",
                    "attempt_index": attempt + 1,
                    "error": e.message[:300],
                })
                trace_id = retry_trace
                continue
            obj = self._parse_json_output(
                record.output, DEBATE_TURN_SCHEMA,
                inject={"round_idx": round_idx, "side": self.side},
            )
            return DebateTurn(
                round_idx=round_idx,
                side=self.side,
                argument=obj["argument"],
                strength=float(obj["strength"]),
                rebuttal_target=obj.get("rebuttal_target", ""),
            )
        raise AssertionError("unreachable: format repair loop must return or raise")

    def _build_prompt(self, narrative: Narrative, round_idx: int,
                      history: List[DebateTurn]) -> str:
        hist_text = "\n".join(
            f"[R{t.round_idx} {t.side}] {t.argument}" for t in history[-6:]
        ) or "（首轮）"
        return (
            f"你是{self.side}研究员。请针对以下假设给出第 {round_idx} 轮论点：\n"
            f"假设：{narrative.economic_logic}\n"
            f"机制：{narrative.mechanism_family}\n"
            f"历史辩论：\n{hist_text}\n"
            f"请输出 JSON：{{argument, strength, rebuttal_target}}"
        )


class DebateSession:
    """
    辩论会话：编排 Bull/Bear 多轮，带轮数预算 + 收敛判据。
    """

    def __init__(self, bull: DebateAgent, bear: DebateAgent,
                 max_rounds: int, convergence_threshold: float):
        self.bull = bull
        self.bear = bear
        self.max_rounds = max_rounds
        self.convergence_threshold = convergence_threshold

    def run(self, narrative: Narrative) -> DebateSummary:
        turns: List[DebateTurn] = []
        bull_points: List[str] = []
        bear_points: List[str] = []
        final_divergence = 1.0
        peak_divergence = 0.0
        converged = False

        for r in range(self.max_rounds):
            # Bull 发言
            b_turn = self.bull.run(narrative, r, turns)
            turns.append(b_turn)
            bull_points.append(b_turn.argument)
            # Bear 发言（看到 Bull 本轮论点后反驳）
            s_turn = self.bear.run(narrative, r, turns)
            turns.append(s_turn)
            bear_points.append(s_turn.argument)
            # v5.6 B-1：对同一主张的立场分歧（非相反语义相减）。
            final_divergence = compute_stance_divergence(
                b_turn.strength, s_turn.strength)
            peak_divergence = max(peak_divergence, final_divergence)
            if final_divergence < self.convergence_threshold:
                converged = True
                break

        return DebateSummary(
            n_rounds=len(turns) // 2,
            final_divergence=final_divergence,
            converged=converged,
            bull_points=bull_points,
            bear_points=bear_points,
            turns=turns,
            llm_call_hashes=self.bull.call_hashes() + self.bear.call_hashes(),
            peak_divergence=peak_divergence,
        )