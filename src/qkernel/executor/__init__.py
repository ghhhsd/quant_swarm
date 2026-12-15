"""
core.executor 包入口。

re-export 受限执行的所有公开接口。
"""
from qkernel.executor.result import ExecutorResult
from qkernel.executor.env import RestrictedEnv
from qkernel.executor.subprocess_executor import SubprocessExecutor
from qkernel.executor.docker_executor import DockerExecutor, SandboxUnavailableError
from qkernel.executor.executor import Executor, ExecutorMode
from qkernel.executor.engine import EngineBackend, EngineConfig
from qkernel.executor.runtime import SandboxRuntime, RuntimeConfig
from qkernel.executor.testset import (
    TestCase, AST_ATTACK_CASES, SEMANTIC_DANGER_CASES,
    RESOURCE_ABUSE_CASES, LEGIT_CASES, all_test_cases,
)
from qkernel.executor.metrics import (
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