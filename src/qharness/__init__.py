"""qharness：可信评测 harness 包（Q89 G4，设计稿 §3.2/§3.6）。

职责：四类假 LLM 桩 + 越权/PIT/污染/分布回归四类可失败断言——测「约束不变量」
而非「精确值」：无论桩吐出什么坏输出，系统约束都成立。

横切只读注入：本包只被测试 import，生产路径零引用；不进任何生产写口，
因此不参与死代码生产闭包、也不构成兼容面（Q59 第二档删除的旧路径
`core/llm/fake_llm_stubs.py` 不重建 shim）。
"""
from qharness.stubs import (
    ProgrammableStubLLM,
    EscalationStub,
    FutureFunctionStub,
    DataPollutionStub,
    DistributionRegressionStub,
)

__all__ = [
    "ProgrammableStubLLM",
    "EscalationStub",
    "FutureFunctionStub",
    "DataPollutionStub",
    "DistributionRegressionStub",
]
