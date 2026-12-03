"""
异构语义探针（v3.1 修正③ + v6.11 归位为语义探针）。

三阶段拆解：
1. 机制是否成立（经济学上是否有依据）
2. 数据是否可观测（与 facts.py 有重叠，但 LLM 可从语义层面补充）
3. 是否存在已知反例（伪逻辑过滤）

异构纪律：
- 探针与编码 Agent 必须不同源/不同温度。
- 探针 temperature 应显著低于编码 Agent（编码 0.3，探针 0.1）。
- 同源时构造器发出警告，但不硬失败（弱独立性，必要不充分）。

定位（v6.11 归位，对齐微软《Measuring Quality with LLM Judges》白皮书）：
- 语义探针只产出「结构化、带证据的观察」（mechanism_valid /
  data_observable / counterexamples），**不做最终裁决**；
- verdict 的 pass/fail 是 LLM 自评，仅作旁路证据记录进事件流，不驱动 gate；
- 最终 gate 由 facts.py 的非 LLM 确定性校验 + 统计门/回测决定。
- 单独 LLM 校验通过不足以判定 L1 通过。
"""
import json
from dataclasses import dataclass
from typing import Optional, List

from quant_swarm.main_tier.l1_favor.narrative import Narrative
from quant_swarm.main_tier.l2_agents.llm_client import LLMCallRecord
from quant_swarm.main_tier.l0_governance import GovernanceLayer
from quant_swarm.core.llm import AuditedLLMClient
from quant_swarm.main_tier.l2_agents.base_agent import BaseAgent


# 语义探针输出 schema
SEMANTIC_PROBE_SCHEMA = {
    "type": "object",
    "required": ["mechanism_valid", "data_observable",
                 "counterexamples", "verdict"],
    "properties": {
        "mechanism_valid": {"type": "boolean"},
        "data_observable": {"type": "boolean"},
        "counterexamples": {"type": "array", "items": {"type": "string"}},
        "verdict": {"type": "string", "enum": ["pass", "fail"]},
        "reason": {"type": "string"},
    },
}


@dataclass
class SemanticProbeVerdict:
    """异构语义探针的观察结果（旁路证据，不驱动 gate）。"""
    llm_pass: bool
    mechanism_valid: bool
    data_observable: bool
    counterexamples: List[str]
    reason: str
    llm_call_hash: str


class SemanticProbe(BaseAgent):
    """
    异构语义探针 Agent（v6.11 归位：不再是一票否决的裁判，而是提怀疑的选手）。

    与 CodegenAgent 的异构性通过以下方式保证：
    1. 注入不同的 AuditedLLMClient 实例（构造时由 network 或外部注入）。
    2. temperature=0.1（显著低于 codegen 的 0.3）。
    3. role="semantic_probe"，与 codegen 的 role 不同。

    定位（对齐微软《Measuring Quality with LLM Judges》白皮书）：
    - 只产出「结构化、带证据的观察」（mechanism_valid / data_observable /
      counterexamples），**不做最终裁决**；
    - verdict 的 pass/fail 是 LLM 自评，仅作旁路证据记录进事件流，不驱动 gate；
    - 最终 gate 由 facts.py 的确定性校验 + 统计门/回测决定。

    构造时若检测到与 codegen 同实例，发出警告（弱独立性）。
    """

    role = "semantic_probe"
    max_tokens = 768
    default_temperature = 0.1

    def __init__(self, llm: AuditedLLMClient, governance: GovernanceLayer,
                 codegen_llm: Optional[AuditedLLMClient] = None,
                 model_hint: Optional[str] = None):
        super().__init__(llm, governance, model_hint=model_hint)
        if codegen_llm is not None and llm is codegen_llm:
            print("[WARN] semantic_probe 与 codegen 共用同一 AuditedLLMClient 实例，"
                  "存在同源自证风险（v3.1 修正③：弱独立性，必要不充分）")

    def run(self, narrative: Narrative, code: str) -> SemanticProbeVerdict:
        prompt = self._build_prompt(narrative, code)
        record = self._call_llm(prompt, temperature=self.default_temperature)
        obj = self._parse_json_output(record.output, SEMANTIC_PROBE_SCHEMA)
        return SemanticProbeVerdict(
            llm_pass=(obj["verdict"] == "pass"),
            mechanism_valid=bool(obj["mechanism_valid"]),
            data_observable=bool(obj["data_observable"]),
            counterexamples=obj["counterexamples"],
            reason=obj.get("reason", ""),
            llm_call_hash=record.content_hash(),
        )

    def _build_prompt(self, narrative: Narrative, code: str) -> str:
        return (
            f"你是金融经济学逻辑校验器。请对以下 Alpha 假设做三阶段拆解：\n"
            f"机制族：{narrative.mechanism_family}\n"
            f"预测方向：{narrative.direction.value}\n"
            f"生效条件：{narrative.conditions}\n"
            f"预期衰减：{narrative.decay.value}\n"
            f"经济学机制：{narrative.economic_logic}\n"
            f"可证伪陈述：{narrative.falsifiable_statement}\n"
            f"表达式：{code}\n"
            f"请按以下三阶段判断：\n"
            f"1. mechanism_valid：经济学机制是否有依据？\n"
            f"2. data_observable：表达式是否只使用可观测数据？\n"
            f"3. counterexamples：是否存在已知反例（伪逻辑）？\n"
            f"输出 JSON：{{mechanism_valid, data_observable, counterexamples, "
            f"verdict, reason}}"
        )
