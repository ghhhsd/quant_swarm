"""
L4 沙箱门面（委托 DSL + 受限执行）。

三层防护：
1. DSL 三层检查（AST + 语义 + 契约）
2. 受限环境（空 builtins + 白名单）
3. 受限执行（子进程/Docker + 超时 + 资源限制）
"""
from dataclasses import dataclass, field
from typing import Optional, Set, Dict, Any

from core.dsl import DSLChecker, DSLCheckResult
from core.executor import (
    Executor, ExecutorMode, ExecutorResult, RestrictedEnv,
)
from main_tier.l1_favor.failure import FailureType


@dataclass
class CheckResult:
    """检查结果。"""
    ok: bool
    stage: str
    reason: Optional[str] = None
    failure_type: Optional[FailureType] = None
    ast_used_fields: Set[str] = field(default_factory=set)
    ast_used_funcs: Set[str] = field(default_factory=set)
    max_depth: int = 0
    inferred_type: Optional[str] = None


class SandboxLayer:
    """L4 沙箱门面。"""

    def __init__(self,
                 executor_mode: ExecutorMode = ExecutorMode.SUBPROCESS,
                 timeout_s: float = 30.0):
        self.dsl_checker = DSLChecker()
        self.executor = Executor(mode=executor_mode, timeout_s=timeout_s)

    def check(self, code: str) -> CheckResult:
        """只做 DSL 检查（快，不执行）。"""
        dsl_result = self.dsl_checker.check(code)
        return CheckResult(
            ok=dsl_result.ok,
            stage=dsl_result.stage,
            reason=dsl_result.reason,
            failure_type=dsl_result.failure_type,
            ast_used_fields=(dsl_result.ast_result.used_fields
                             if dsl_result.ast_result else set()),
            ast_used_funcs=(dsl_result.ast_result.used_funcs
                            if dsl_result.ast_result else set()),
            max_depth=(dsl_result.ast_result.max_depth
                       if dsl_result.ast_result else 0),
            inferred_type=dsl_result.inferred_type,
        )

    def execute(self, code: str,
                panel: Dict[str, Any]) -> ExecutorResult:
        """完整执行：DSL 检查 → 受限环境 → 受限执行。"""
        dsl_result = self.dsl_checker.check(code)
        if not dsl_result.ok:
            return ExecutorResult(
                ok=False, mode=self.executor.mode.value,
                reason=f"[{dsl_result.stage}] {dsl_result.reason}",
                failure_type=dsl_result.failure_type,
            )

        env = RestrictedEnv(panel, self.dsl_checker.contract)
        env_globals = env.build_globals()
        return self.executor.execute(code, env_globals)