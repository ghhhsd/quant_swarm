"""
core.executor 包入口。

re-export 受限执行的所有公开接口。
"""
from quant_swarm.core.executor.result import ExecutorResult
from quant_swarm.core.executor.env import RestrictedEnv
from quant_swarm.core.executor.subprocess_executor import SubprocessExecutor
from quant_swarm.core.executor.docker_executor import DockerExecutor, SandboxUnavailableError
from quant_swarm.core.executor.executor import Executor, ExecutorMode
from quant_swarm.core.executor.engine import EngineBackend, EngineConfig
from quant_swarm.core.executor.runtime import SandboxRuntime, RuntimeConfig
from quant_swarm.core.executor.testset import (
    TestCase, AST_ATTACK_CASES, SEMANTIC_DANGER_CASES,
    RESOURCE_ABUSE_CASES, LEGIT_CASES, all_test_cases,
)
from quant_swarm.core.executor.metrics import (
    ExecutorSecurityMetrics, compute_metrics,
)

__all__ = [
    "ExecutorResult",
    "RestrictedEnv",
    "SubprocessExecutor",
    "DockerExecutor",
    "SandboxUnavailableError",
    "Executor", "ExecutorMode",
    "EngineBackend", "EngineConfig",
    "SandboxRuntime", "RuntimeConfig",
    "TestCase", "AST_ATTACK_CASES", "SEMANTIC_DANGER_CASES",
    "RESOURCE_ABUSE_CASES", "LEGIT_CASES", "all_test_cases",
    "ExecutorSecurityMetrics", "compute_metrics",
]