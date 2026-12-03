"""L4 安全执行与沙箱层（委托 core.dsl + core.executor）。"""
from quant_swarm.main_tier.l4_sandbox.sandbox import SandboxLayer, CheckResult

__all__ = ["SandboxLayer", "CheckResult"]