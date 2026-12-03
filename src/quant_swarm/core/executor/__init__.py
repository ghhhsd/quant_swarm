"""
core.executor 包入口。

re-export 受限执行的所有公开接口。
"""
from core.executor.result import ExecutorResult
from core.executor.env import RestrictedEnv
from core.executor.subprocess_executor import SubprocessExecutor
from core.executor.docker_executor import DockerExecutor, SandboxUnavailableError
from core.executor.executor import Executor, ExecutorMode
from core.executor.engine import EngineBackend, EngineConfig
from core.executor.runtime import SandboxRuntime, RuntimeConfig
from core.executor.testset import (
    TestCase, AST_ATTACK_CASES, SEMANTIC_DANGER_CASES,
    RESOURCE_ABUSE_CASES, LEGIT_CASES, all_test_cases,
)
from core.executor.metrics import (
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