"""
执行结果数据结构。

关键设计：
1. 成功/失败都带原因，失败归为 BACKTEST（运行时异常）。
2. 带执行耗时，用于监控。
3. 带模式标识（subprocess / docker），便于审计。
"""
from dataclasses import dataclass
from typing import Optional, Any, Dict

from quant_swarm.main_tier.l1_favor.failure import FailureType


@dataclass
class ExecutorResult:
    """执行结果。"""
    ok: bool
    mode: str  # "subprocess" / "docker"
    reason: Optional[str] = None
    failure_type: Optional[FailureType] = None
    stdout: str = ""
    stderr: str = ""
    duration_s: float = 0.0
    return_value: Any = None
    regime_metrics: Optional[Dict[str, Any]] = None
    timed_out: bool = False
    oom: bool = False
    # v2 §7 阶段 3 延伸：执行结果必须自证来自哪个世界（STUB/REAL）。
    # 默认 "real" 保持既有调用零改动；STUB 世界由 SandboxLayer 显式写入，
    # 使桩跑出的分数无法混进真机 N（对齐 v6.0「降级产物不计 N」）。
    run_mode: str = "real"
    run_mode_fingerprint: str = ""

    def to_dict(self):
        return {
            "ok": self.ok,
            "mode": self.mode,
            "reason": self.reason,
            "failure_type": (self.failure_type.value
                             if self.failure_type else None),
            "duration_s": self.duration_s,
            "regime_metrics": self.regime_metrics or {},
            "timed_out": self.timed_out,
            "oom": self.oom,
            "stdout_len": len(self.stdout),
            "stderr_len": len(self.stderr),
            "run_mode": self.run_mode,
            "run_mode_fingerprint": self.run_mode_fingerprint,
        }