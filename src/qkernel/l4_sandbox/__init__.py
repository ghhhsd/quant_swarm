"""L4 安全执行与沙箱层（qkernel 真相源，Q90 G2 全量收尾）。

委托 qkernel.dsl + qkernel.executor；旧路径 `quant_swarm.main_tier.l4_sandbox`
保留薄 shim 转发（零行为变更）。
"""
from qkernel.l4_sandbox.sandbox import SandboxLayer, CheckResult

__all__ = ["SandboxLayer", "CheckResult"]
