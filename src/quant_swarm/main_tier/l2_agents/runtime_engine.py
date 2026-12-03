"""
运行时引擎（借鉴 Harness 的 Agent 循环）。

关键设计：
- 模型调用、输出治理、工具执行、记忆更新在同一个循环内交替发生。
- 不是"分析师跑完 → 辩论跑完 → 编码跑完"，而是"每一步都可能调工具/查记忆/被治理"。

循环模式（参考 Harness 指南）：
1. 构造消息（上下文 + 历史 + 工具信息）
2. 调 LLM
3. 输出治理（格式校正 + 语义验证 + 安全检查）
4. 若需要工具：执行工具
5. 更新记忆
6. 检查是否完成
7. 未完成 → 回到 1
"""
from dataclasses import dataclass, field
from typing import List, Optional, Dict, Any
from enum import Enum

from quant_swarm.main_tier.l2_agents.base_agent import BaseAgent, AgentFailure
from quant_swarm.main_tier.l2_agents.tool_layer import ToolLayer, ToolResult
from quant_swarm.main_tier.l2_agents.output_governor import OutputGovernor
from quant_swarm.main_tier.l7_agent_evolution.shared_memory import SharedMemory
from quant_swarm.main_tier.l0_governance import GovernanceLayer
from quant_swarm.main_tier.l1_favor.narrative import Narrative, NarrativeCommitment
from quant_swarm.main_tier.l1_favor.failure import FailureType
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import RUNTIME_LOOP_COMPLETED

class LoopState(str, Enum):
    INIT = "init"
    THINKING = "thinking"
    TOOL_CALLING = "tool_calling"
    GOVERNING = "governing"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass
class LoopIteration:
    """单次循环迭代的记录。"""
    iteration_idx: int
    agent_role: str
    prompt_hash: str
    output_hash: str
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    governed: bool = False
    governance_reason: Optional[str] = None


@dataclass
class RuntimeResult:
    """运行时结果。"""
    completed: bool
    final_state: LoopState
    iterations: List[LoopIteration]
    code: Optional[str] = None
    failure_type: Optional[FailureType] = None
    reason: Optional[str] = None


class RuntimeEngine:
    """
    Agent 运行时引擎。

    管理"思考 → 工具 → 治理 → 记忆"的循环。
    """

    def __init__(self,
                 governance: GovernanceLayer,
                 tool_layer: ToolLayer,
                 output_governor: OutputGovernor,
                 shared_memory: SharedMemory,
                 event_log: Optional[EventLog] = None,
                 max_iterations: int = 10):
        # v5.5：本引擎为 v3.4 遗留骨架（_call_llm 未接真实 LLM），
        # 运行时不接入主链路；实际编排走 orchestration.Orchestrator。
        import warnings
        warnings.warn(
            "RuntimeEngine 已弃用（v3.4 遗留骨架），请使用 orchestration.Orchestrator",
            DeprecationWarning, stacklevel=2,
        )
        self.gov = governance
        self.tools = tool_layer
        self.governor = output_governor
        self.memory = shared_memory
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self.max_iterations = max_iterations

    def run(self, narrative: Narrative,
            commitment: NarrativeCommitment) -> RuntimeResult:
        """
        运行 Agent 循环。

        状态机：INIT → THINKING → (TOOL_CALLING) → GOVERNING → COMPLETED/FAILED
        """
        state = LoopState.INIT
        iterations: List[LoopIteration] = []
        code: Optional[str] = None

        for i in range(self.max_iterations):
            # 1) 构造消息（含记忆）
            memory_context = self.memory.get_for_agent(
                agent_role="codegen",  # 简化：当前循环以 codegen 为主
            )
            prompt = self._build_prompt(narrative, commitment,
                                        memory_context, iterations)

            # 2) 调 LLM
            state = LoopState.THINKING
            self.gov.consume_token(len(prompt) // 2)  # 简化估算
            try:
                output = self._call_llm(prompt)
            except Exception as e:
                return RuntimeResult(
                    completed=False, final_state=LoopState.FAILED,
                    iterations=iterations,
                    failure_type=FailureType.LOGIC,
                    reason=f"LLM 调用失败: {e}",
                )

            iteration = LoopIteration(
                iteration_idx=i,
                agent_role="codegen",
                prompt_hash=hashlib.sha256(prompt.encode()).hexdigest()[:16],
                output_hash=hashlib.sha256(output.encode()).hexdigest()[:16],
            )

            # 3) 输出治理（在循环内，不是事后）
            state = LoopState.GOVERNING
            governed = self.governor.govern(output, expected_schema="codegen")
            iteration.governed = governed.ok
            iteration.governance_reason = governed.reason

            if not governed.ok:
                # 治理失败 → 把失败原因注入下一轮提示词
                iterations.append(iteration)
                continue  # 重试

            # 4) 工具调用（若输出包含工具调用意图）
            if governed.tool_calls:
                state = LoopState.TOOL_CALLING
                for tc in governed.tool_calls:
                    tool_result = self.tools.execute(tc["name"], tc["args"])
                    iteration.tool_calls.append({
                        "name": tc["name"],
                        "result": tool_result.to_dict(),
                    })

            # 5) 更新记忆
            self.memory.update(
                agent_role="codegen",
                iteration=i,
                output=governed.cleaned_output,
            )

            # 6) 检查是否完成
            if governed.is_final:
                code = governed.cleaned_output
                iterations.append(iteration)
                state = LoopState.COMPLETED
                break

            iterations.append(iteration)

        # 7) 记录轨迹
        self.event_log.append(RUNTIME_LOOP_COMPLETED, {
            "hid": narrative.hid,
            "completed": state == LoopState.COMPLETED,
            "n_iterations": len(iterations),
            "iterations": [
                {"idx": it.iteration_idx, "governed": it.governed,
                 "n_tools": len(it.tool_calls)}
                for it in iterations
            ],
        })

        return RuntimeResult(
            completed=(state == LoopState.COMPLETED),
            final_state=state,
            iterations=iterations,
            code=code,
            failure_type=None if state == LoopState.COMPLETED else FailureType.LOGIC,
        )

    def _build_prompt(self, narrative, commitment, memory_context, iterations):
        """构造循环提示词。"""
        history = "\n".join(
            f"[轮 {it.iteration_idx}] 输出哈希: {it.output_hash}"
            for it in iterations[-3:]
        )
        return (
            f"叙事：{narrative.economic_logic}\n"
            f"记忆：{memory_context}\n"
            f"最近历史：\n{history}\n"
            f"请生成受限 DSL 表达式，或调用工具获取更多信息。"
        )

    def _call_llm(self, prompt: str) -> str:
        """调 LLM（占位，接真实客户端）。"""
        raise NotImplementedError("接真实 LLM 时实现")