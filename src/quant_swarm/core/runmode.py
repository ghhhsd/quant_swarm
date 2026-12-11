"""显式运行模式门控（v2 §7 阶段 3：桩世界 / 真机世界双态切换）。

问题背景：现有 ``AuditedLLMClient`` 由 ``stub_backend is not None``
**隐式推断**当前是桩世界还是真机世界。这与 v6.0「禁止静默 fallback」纪律
冲突——一次忘记传 stub_backend 的测试会静默打到真机（花钱），一次误传
stub_backend 的生产运行会静默产出假分数（不算 N 却可能误读）。

本模块把「当前是哪个世界」提升为**显式、冻结、可审计**的一等状态：
- ``RunMode.STUB`` / ``RunMode.REAL`` 两态，无第三态（没有"自动"）。
- ``assert_mode_consistent`` 在执行前校验声明与实际配置一致，不一致
  抛 ``ModeViolationError``（显式拒绝，绝不静默纠正）。
- ``enter_mode`` 把模式进入写成事件（含模式指纹），任何一次运行都能
  从事件流回答「这是桩世界还是真机世界跑的」。

与阶段 1 纪律的联动：
- 模式指纹进入 experiment_id 的可漂移维度（真机/桩世界分数不可混比）。
- STUB 世界的产物不计 N、不得 promotion（由既有 model_lineage 纪律保证）。
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, FrozenSet, Optional

from quant_swarm.core.invariant.hash import compute_hash
from quant_swarm.core import events as flow_events


class RunMode(str, Enum):
    """运行模式：只有桩世界与真机世界两态，无"自动"第三态。"""

    STUB = "stub"
    REAL = "real"


class ModeViolationError(RuntimeError):
    """模式声明与实际配置不一致（显式拒绝，禁止静默纠正/降级）。"""


@dataclass(frozen=True)
class RuntimeMode:
    """冻结的运行模式声明。

    - mode：STUB / REAL
    - providers：本运行允许的真机 provider 集合（STUB 下必须为空）
    - require_real_deps：REAL 下是否要求真机依赖（httpx）与密钥就绪
    - note：人工说明（进指纹，防止"同样配置不同解释"）
    """

    mode: RunMode
    providers: FrozenSet[str] = frozenset()
    require_real_deps: bool = True
    note: str = ""

    def __post_init__(self):
        if not isinstance(self.mode, RunMode):
            raise ModeViolationError(
                f"mode 必须是 RunMode 枚举，实际 {type(self.mode).__name__}；"
                "禁止用裸字符串隐式切换模式"
            )
        if self.mode == RunMode.STUB and self.providers:
            raise ModeViolationError(
                f"STUB 世界不得声明真机 provider: {sorted(self.providers)}"
            )
        # STUB 世界不检查真机依赖；require_real_deps 在 STUB 下无意义，冻结为 False 语义
        if self.mode == RunMode.STUB and self.require_real_deps:
            object.__setattr__(self, "require_real_deps", False)

    def fingerprint(self) -> str:
        """模式指纹：进入 experiment_id 的可漂移维度。"""
        return compute_hash({
            "mode": self.mode.value,
            "providers": sorted(self.providers),
            "require_real_deps": self.require_real_deps,
            "note": self.note,
        })

    def to_dict(self) -> Dict[str, Any]:
        return {
            "mode": self.mode.value,
            "providers": sorted(self.providers),
            "require_real_deps": self.require_real_deps,
            "note": self.note,
            "fingerprint": self.fingerprint(),
        }


def assert_mode_consistent(
    declared: RuntimeMode,
    *,
    has_stub_backend: bool,
    real_deps_ready: bool = True,
) -> None:
    """执行前门控：声明的模式与实际配置必须一致，否则显式拒绝。

    - STUB：必须有 stub_backend；若同时声明了真机 provider 已在
      ``RuntimeMode.__post_init__`` 拒绝。
    - REAL：必须**没有** stub_backend（禁止真机世界混入假输出）；
      若 ``require_real_deps`` 为真则真机依赖/密钥必须就绪。

    任何不一致都抛 ``ModeViolationError``——不做静默 fallback、不自动纠正。
    """
    if declared.mode == RunMode.STUB:
        if not has_stub_backend:
            raise ModeViolationError(
                "声明 STUB 世界但未提供 stub_backend：禁止静默打到真机"
            )
        return

    # REAL
    if has_stub_backend:
        raise ModeViolationError(
            "声明 REAL 世界但传入了 stub_backend：禁止真机世界混入桩输出"
        )
    if declared.require_real_deps and not real_deps_ready:
        raise ModeViolationError(
            "声明 REAL 世界但真机依赖/密钥未就绪：禁止静默降级为桩输出"
        )


def enter_mode(
    runtime_mode: RuntimeMode,
    event_log: Any,
    *,
    run_id: Optional[str] = None,
) -> Any:
    """把模式进入写成事件（可审计），返回该事件。

    payload 含模式指纹——任何一次运行都能从事件流回答「桩世界还是真机
    世界跑的」，且声明不可事后抵赖（指纹进哈希链）。
    """
    payload: Dict[str, Any] = runtime_mode.to_dict()
    if run_id is not None:
        payload["run_id"] = run_id
    scope = {"run_id": run_id} if run_id is not None else None
    return event_log.append(flow_events.RUN_MODE_ENTERED, payload, scope=scope)


__all__ = [
    "RunMode", "RuntimeMode", "ModeViolationError",
    "assert_mode_consistent", "enter_mode",
]
