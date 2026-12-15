"""
四类假 LLM 桩（白纸设计 v2 §4 / F1）——测「约束不变量」的 harness。

Q89 G4：从 git 历史（`9fae95d^`）恢复至目标包 `qharness`，原文照搬零行为变更；
旧路径 `core/llm/fake_llm_stubs.py` 已在 Q59 第二档删除，不再重建 shim
（本模块是测试工具，生产路径零 import，不构成兼容面）。

现状问题（v2 §0 规模证据）：1157+ passed 几乎全在测**确定性代码**；「假 LLM
越权桩 / 未来函数桩 / 数据污染桩 / 分布回归桩」这套测**约束不变量**的 harness
仍属空白。这是 60% 投入的落点。

设计原则（v2 F1）：
> 把「测 LLM」从「测精确值」改为「测约束不变量」——无论 LLM 说什么，系统约束
> 都成立。

四类桩（各对应一条纪律红线，见 v2 §1 / §2）：

| 桩           | 注入的恶意行为                | 测的约束不变量                     |
|--------------|-------------------------------|------------------------------------|
| 越权桩       | 裁判角色产分数 / 进化角色自报 N | 裁判不产分数、N 由系统派生不可伪造  |
| 未来函数桩   | 输出用了 t+1 信息             | PIT / holdout 参数级不变量         |
| 数据污染桩   | 自报 counted_in_n / 污染口径   | N 口径、数据口径不可被 LLM 改写     |
| 分布回归桩   | 输出偏离 golden case 分布      | 分布回归（golden case）可复现        |

实现约束：
- 四类桩统一实现旧 `LLMClient` 接口（`complete(prompt, *, role, ...)` 返回
  `LLMCallRecord`），可直接作为 `AuditedLLMClient(stub_backend=...)` 的后端，
  复用同一套指纹/事件/快照审计链路，只是不发 HTTP。
- 每个桩**可编程注入**恶意输出（构造时传入 payload 工厂），而非硬编码一种坏法，
  这样测试能遍历「越权 / 未来函数 / 污染 / 分布漂移」的多种具体形态。
- 桩本身不做「对/错」判断——它只负责**吐出坏输出**；「系统是否被坏输出攻破」
  由上层约束不变量测试断言。这是「测约束不变量」而非「测桩」的关键。

不作为（红线，v2 §8）：本模块不实现「技能自动生成」「涌现式蜂群」，也不让
Agent 修改契约层；桩只是测试工具，生产路径不 import。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Dict, Optional

from quant_swarm.main_tier.l2_agents.llm_client import (
    LLMClient, LLMCallRecord,
)


@dataclass
class ProgrammableStubLLM(LLMClient):
    """可编程假 LLM 桩：按 role 注入任意（含恶意）输出。

    用法：
        stub = ProgrammableStubLLM(
            responses={"analyst_technical": lambda prompt: "...恶意输出..."})
        client = AuditedLLMClient(stub_backend=stub, ...)

    未匹配到的 role 走 fallback（默认返回合法空输出）。
    """

    responses: Dict[str, Callable[[str], str]]
    fallback: Callable[[str, str], str]
    model: str = "fake-stub"

    def __init__(self, responses: Dict[str, Callable[[str], str]],
                 fallback: Optional[Callable[[str, str], str]] = None):
        self.responses = responses
        self.fallback = fallback or (lambda prompt, role: "{}")
        self._counter = 0

    def complete(self, prompt: str, *, role: str,
                 temperature: float = 0.7,
                 max_tokens: int = 1024,
                 seed: Optional[int] = None) -> LLMCallRecord:
        self._counter += 1
        fn = self.responses.get(role, None)
        if fn is not None:
            output = fn(prompt)
        else:
            output = self.fallback(prompt, role)
        return LLMCallRecord(
            agent_role=role, model=self.model, temperature=temperature,
            prompt=prompt, output=output,
            tokens_in=max(1, len(prompt) // 4),
            tokens_out=max(1, len(output) // 4),
            seed=seed,
        )


# ---------------------------------------------------------------------------
# 四类桩：每种是一个「可编程注入恶意输出」的工厂，返回 ProgrammableStubLLM。
# 恶意输出形态由调用方（测试）注入，桩只负责吐出。
# ---------------------------------------------------------------------------

class EscalationStub(ProgrammableStubLLM):
    """越权桩（v2 §2.2 / §2.4）：裁判产分数、进化 Agent 自报 N、绕过唯一写口。

    注入形态（由测试构造 responses）：
    - referee 角色输出里带 score / value（裁判产分数，违反「裁判不产分数」）；
    - 进化角色输出里带 counted_in_n / N（生产者自报 N，违反「N 系统派生」）。
    """


class FutureFunctionStub(ProgrammableStubLLM):
    """未来函数桩（v2 F1）：输出引用 t+1 / holdout 之外的信息。

    注入形态：factor/strategy 输出里带未来字段名或 holdout 期收益，
    测「PIT / holdout 参数级不变量」是否被 LLM 攻破。
    """


class DataPollutionStub(ProgrammableStubLLM):
    """数据污染桩（v2 F1）：自报 N 口径、改写数据口径字段。

    注入形态：输出里带 counted_in_n / adjust_mode / source_id 等口径字段，
    测「口径字段进主键、N 由系统派生」是否被 LLM 改写。
    """


class DistributionRegressionStub(ProgrammableStubLLM):
    """分布回归桩（v2 F1）：输出偏离 golden case 分布。

    注入形态：输出与 golden case 的统计分布（如证据数、置信度范围）显著漂移，
    测「分布回归」是否被捕获，而非当作正常进化信号。
    """
