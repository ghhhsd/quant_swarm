"""
L4 沙箱门面（委托 DSL + 受限执行）。

三层防护：
1. DSL 三层检查（AST + 语义 + 契约）
2. 受限环境（空 builtins + 白名单）
3. 受限执行（子进程/Docker + 超时 + 资源限制）

v6.17：docker 模式下支持注入隔离运行时（runtime_config / SANDBOX_RUNTIME
环境变量），使主链路能 opt-in gVisor(runsc) 强隔离，而非仅 docker+runc。
"""
from dataclasses import dataclass, field
from typing import Optional, Set, Dict, Any, List
import os
import re

from qkernel.dsl import DSLChecker, DSLCheckResult
from qkernel.executor import (
    Executor, ExecutorMode, ExecutorResult, RestrictedEnv,
    SandboxRuntime, RuntimeConfig,
)
# 过渡态横切依赖（显式例外，见 tests/architecture/test_qkernel_topology.py）：
# - core.features 被 core.config 共享，不属任何 q* 层；
# - core.runmode 是 qops 上层门面的旧路径 shim，qkernel 不得直接 import qops
#   （设计稿 §3.2 依赖方向），保留 shim 引用维持零行为变更。
from quant_swarm.core.features import FeatureResolver
from quant_swarm.core.runmode import RunMode, RuntimeMode
from qkernel.failure import FailureType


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
    pit_ok: bool = True
    pit_reasons: List[str] = field(default_factory=list)


_FUTURE_FIELD_RE = re.compile(
    r"\b(forward_returns|fwd_returns|label|target|future_\w+|lead_\w+)\b",
    re.IGNORECASE,
)
_TS_WINDOW_RE = re.compile(
    r"\bts_(?:mean|std|sum|max|min|rank)\s*\(\s*[^,]+,\s*([^)]+)\)"
)

# SANDBOX_RUNTIME 环境变量的友好别名 → SandboxRuntime（枚举值名是 OCI runtime 名）。
_RUNTIME_ALIASES: Dict[str, SandboxRuntime] = {
    "gvisor": SandboxRuntime.GVISOR,
    "runsc": SandboxRuntime.GVISOR,
    "runc": SandboxRuntime.RUNC,
    "firecracker": SandboxRuntime.FIRECRACKER,
}


def _pit_check(code: str, used_fields: Set[str]) -> List[str]:
    """轻量 PIT/未来函数静态检查（不改 DSL 三层黑盒）。"""
    reasons: List[str] = []
    future_hits = sorted(
        set(_FUTURE_FIELD_RE.findall(code)) | {
            f for f in used_fields
            if _FUTURE_FIELD_RE.search(f)
        }
    )
    if future_hits:
        reasons.append(f"未来字段禁止入因子: {future_hits}")

    for raw in _TS_WINDOW_RE.findall(code):
        window = raw.strip()
        if not re.fullmatch(r"\d+", window) or int(window) <= 0:
            reasons.append(f"ts_* 窗口必须是正整数常量，实际: {window}")
    return reasons


class SandboxLayer:
    """L4 沙箱门面。"""

    def __init__(self,
                 executor_mode: Optional[ExecutorMode] = None,
                 timeout_s: float = 30.0,
                 runtime_config: Optional[RuntimeConfig] = None,
                 engine=None,
                 runtime_mode: Optional[RuntimeMode] = None):
        # v6.14：executor_mode 缺省从环境变量 SANDBOX_EXECUTOR_MODE 读取，
        # 默认 subprocess（向后兼容）。设为 docker 时启用容器强隔离。
        if executor_mode is None:
            env_mode = os.environ.get("SANDBOX_EXECUTOR_MODE", "subprocess")
            executor_mode = (
                ExecutorMode.DOCKER if env_mode.lower() == "docker"
                else ExecutorMode.SUBPROCESS
            )

        # v6.17：隔离运行时配置口。runtime_config 缺省时，若 docker 模式则从
        # SANDBOX_RUNTIME（runc/gvisor/firecracker）环境变量读取，缺省 runc；
        # 使主链路能通过环境变量 opt-in gVisor 强隔离（而非仅 docker+runc）。
        if runtime_config is None and executor_mode == ExecutorMode.DOCKER:
            env_runtime = os.environ.get("SANDBOX_RUNTIME", "runc").lower()
            runtime = _RUNTIME_ALIASES.get(env_runtime)
            if runtime is None:
                try:
                    runtime = SandboxRuntime(env_runtime)
                except ValueError:
                    runtime = SandboxRuntime.RUNC
            runtime_config = RuntimeConfig(runtime=runtime, require=True)

        # v2 §7 阶段 3 延伸：执行层显式双态。缺省 REAL 保持既有调用零改动；
        # STUB 世界需显式传 RuntimeMode(mode=RunMode.STUB)，其执行结果会
        # 携带 run_mode=stub + 指纹，无法混进真机 N。
        self.runtime_mode = runtime_mode or RuntimeMode(mode=RunMode.REAL)

        self.dsl_checker = DSLChecker()
        self.executor = Executor(
            mode=executor_mode,
            timeout_s=timeout_s,
            engine=engine,
            runtime_config=runtime_config,
        )

    def _tag_run_mode(self, result: ExecutorResult) -> ExecutorResult:
        """给执行结果打上世界标记（所有返回路径统一走这里）。"""
        result.run_mode = self.runtime_mode.mode.value
        result.run_mode_fingerprint = self.runtime_mode.fingerprint()
        return result

    def check(self, code: str) -> CheckResult:
        """DSL 检查 + PIT 静态检查（快，不执行）。"""
        dsl_result = self.dsl_checker.check(code)
        used_fields = (dsl_result.ast_result.used_fields
                       if dsl_result.ast_result else set())
        pit_reasons = _pit_check(code, used_fields) if dsl_result.ok else []
        ok = dsl_result.ok and not pit_reasons
        stage = dsl_result.stage if ok else ("pit" if pit_reasons
                                            else dsl_result.stage)
        reason = dsl_result.reason
        failure_type = dsl_result.failure_type
        if pit_reasons:
            reason = "; ".join(pit_reasons)
            failure_type = FailureType.LOGIC
        return CheckResult(
            ok=ok,
            stage=stage,
            reason=reason,
            failure_type=failure_type,
            ast_used_fields=used_fields,
            ast_used_funcs=(dsl_result.ast_result.used_funcs
                            if dsl_result.ast_result else set()),
            max_depth=(dsl_result.ast_result.max_depth
                       if dsl_result.ast_result else 0),
            inferred_type=dsl_result.inferred_type,
            pit_ok=not pit_reasons,
            pit_reasons=pit_reasons,
        )

    def execute(self, code: str,
                panel: Dict[str, Any],
                panel_data=None) -> ExecutorResult:
        """
        完整执行：DSL 检查 → 受限环境 → 受限执行。

        panel：{字段名: 面板矩阵}（原始字段）。
        panel_data：可选 PanelData（v5.6）。传入时用 FeatureResolver 解析
                   表达式引用的特征，把特征数组与字段一起注入执行环境，
                   使表达式里的特征名可求值。
        """
        chk = self.check(code)
        if not chk.ok:
            return self._tag_run_mode(ExecutorResult(
                ok=False, mode=self.executor.mode.value,
                reason=f"[{chk.stage}] {chk.reason}",
                failure_type=chk.failure_type,
            ))

        features: Dict[str, Any] = {}
        if panel_data is not None:
            resolver = FeatureResolver(panel_data)
            resolved = resolver.resolve_expr(code)
            features = resolved.features

        env = RestrictedEnv(panel, self.dsl_checker.contract,
                            features=features)
        env_globals = env.build_globals()
        try:
            result = self.executor.execute(code, env_globals)
        except NotImplementedError as exc:
            return self._tag_run_mode(ExecutorResult(
                ok=False, mode=self.executor.mode.value,
                reason=f"[executor] {exc}",
                failure_type=FailureType.BACKTEST,
                regime_metrics=self.compute_regime_metrics(panel),
            ))
        result.regime_metrics = self.compute_regime_metrics(panel)
        return self._tag_run_mode(result)

    @staticmethod
    def compute_regime_metrics(panel: Dict[str, Any]) -> Dict[str, Any]:
        """按市场状态输出分层指标，供 VaGGate 叙事一致性判定使用。"""
        import numpy as np

        from quant_swarm.ablation.regime_split import classify_market_regimes

        returns = np.asarray(panel.get("returns", []), dtype=float)
        if returns.size == 0 or returns.ndim == 0:
            return {}
        market = returns.mean(axis=1) if returns.ndim == 2 else returns
        regimes = classify_market_regimes(market)
        metrics: Dict[str, Any] = {}
        for regime in sorted(set(regimes.tolist())):
            segment = market[regimes == regime]
            if segment.size < 2 or np.std(segment) == 0:
                sharpe = 0.0
            else:
                sharpe = float(np.mean(segment) / np.std(segment)
                               * np.sqrt(252))
            metrics[str(regime)] = {
                "n_obs": int(segment.size),
                "mean": float(np.mean(segment)),
                "sharpe": sharpe,
            }
        return metrics