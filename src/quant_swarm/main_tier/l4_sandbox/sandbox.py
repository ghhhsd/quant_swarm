"""
L4 沙箱门面（委托 DSL + 受限执行）。

三层防护：
1. DSL 三层检查（AST + 语义 + 契约）
2. 受限环境（空 builtins + 白名单）
3. 受限执行（子进程/Docker + 超时 + 资源限制）
"""
from dataclasses import dataclass, field
from typing import Optional, Set, Dict, Any, List
import os
import re

from core.dsl import DSLChecker, DSLCheckResult
from core.executor import (
    Executor, ExecutorMode, ExecutorResult, RestrictedEnv,
)
from core.features import FeatureResolver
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
    pit_ok: bool = True
    pit_reasons: List[str] = field(default_factory=list)


_FUTURE_FIELD_RE = re.compile(
    r"\b(forward_returns|fwd_returns|label|target|future_\w+|lead_\w+)\b",
    re.IGNORECASE,
)
_TS_WINDOW_RE = re.compile(
    r"\bts_(?:mean|std|sum|max|min|rank)\s*\(\s*[^,]+,\s*([^)]+)\)"
)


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
                 timeout_s: float = 30.0):
        # v6.14：executor_mode 缺省从环境变量 SANDBOX_EXECUTOR_MODE 读取，
        # 默认 subprocess（向后兼容）。设为 docker 时启用容器强隔离。
        if executor_mode is None:
            env_mode = os.environ.get("SANDBOX_EXECUTOR_MODE", "subprocess")
            executor_mode = (
                ExecutorMode.DOCKER if env_mode.lower() == "docker"
                else ExecutorMode.SUBPROCESS
            )
        self.dsl_checker = DSLChecker()
        self.executor = Executor(mode=executor_mode, timeout_s=timeout_s)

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
            return ExecutorResult(
                ok=False, mode=self.executor.mode.value,
                reason=f"[{chk.stage}] {chk.reason}",
                failure_type=chk.failure_type,
            )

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
            return ExecutorResult(
                ok=False, mode=self.executor.mode.value,
                reason=f"[executor] {exc}",
                failure_type=FailureType.BACKTEST,
                regime_metrics=self.compute_regime_metrics(panel),
            )
        result.regime_metrics = self.compute_regime_metrics(panel)
        return result

    @staticmethod
    def compute_regime_metrics(panel: Dict[str, Any]) -> Dict[str, Any]:
        """按市场状态输出分层指标，供 VaGGate 叙事一致性判定使用。"""
        import numpy as np

        from ablation.regime_split import classify_market_regimes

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