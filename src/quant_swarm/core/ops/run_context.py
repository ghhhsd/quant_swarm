"""一次运行的统一运维门面（v2 §7 阶段 5：调度 / 成本 / trace）。

现状缺口：``CostTracker``（金额）、``BudgetGuard``（预算）、``Tracer``
（span）各自成段，没有「一次运行」的边界——无法回答「这次运行的成本是
多少、trace 在哪、是哪个世界跑的」。本模块补这个边界，**整合而非重造**：

- 成本计算委托 ``CostTracker``（不重算金额）。
- span 委托 ``Tracer``（span 只引用 event_ref，不做权威存储——OTel 红线）。
- 运行模式来自阶段 3 的 ``RuntimeMode``（STUB / REAL 显式）。
- 成本/trace 用阶段 1 的三态语义表达缺失，禁止悄悄返回 0 / None：
  * STUB 世界成本 = ``Unavailable("STUB 世界无真机成本")``（假输出不算真机成本，
    符合 v6.0「降级产物不计 N」纪律）；
  * 无调用记录 = ``Missing("本次运行尚无 LLM 调用")``；
  * 有记录 = ``Some(成本)``。

结束时 ``close()`` 写 ``run_context_closed`` 事件（含模式指纹 + 成本摘要 +
span 数 + trace_id），一次运行可完整回查。
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from quant_swarm.core import events as flow_events
from quant_swarm.core.llm.cost_tracker import CostTracker
from quant_swarm.core.observability.tracer import Tracer
from quant_swarm.core.runmode import RuntimeMode, RunMode
# Q59 接线：三态实现已下沉中立包（quant_panel.tristate），这里不再依赖
# 已删除的 quant_swarm.core.tristate；语义与断言保持不变。
from quant_panel import (
    TriState, some, missing, unavailable, is_some, unwrap,
)


@dataclass
class RunSummary:
    """一次运行的可审计摘要（close 时产出并落事件）。"""

    run_id: str
    trace_id: str
    mode: str
    mode_fingerprint: str
    n_calls: int
    total_cost_cny: TriState[float]   # 三态：STUB 不可用 / 无记录缺失 / 有值
    n_spans: int
    cost_note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        cost = self.total_cost_cny
        if is_some(cost):
            cost_value: Optional[float] = unwrap(cost)
        else:
            cost_value = None
        return {
            "run_id": self.run_id,
            "trace_id": self.trace_id,
            "mode": self.mode,
            "mode_fingerprint": self.mode_fingerprint,
            "n_calls": self.n_calls,
            "total_cost_cny": cost_value,
            "cost_state": type(cost).__name__,
            "cost_note": getattr(cost, "reason", "") or self.cost_note,
            "n_spans": self.n_spans,
        }


class RunContext:
    """一次运行的调度 / 成本 / trace 门面。

    持有一个 CostTracker（可注入，默认新建）与一个 Tracer；所有权威数据
    仍住 event_log，本类只是显式边界 + 摘要产出者。
    """

    def __init__(
        self,
        mode: RuntimeMode,
        event_log: Any,
        *,
        run_id: Optional[str] = None,
        cost_tracker: Optional[CostTracker] = None,
        tracer: Optional[Tracer] = None,
    ):
        self.mode = mode
        self.event_log = event_log
        self.run_id = run_id or uuid.uuid4().hex[:16]
        self.trace_id = uuid.uuid4().hex
        self._cost = cost_tracker or CostTracker(event_log=event_log)
        self._tracer = tracer or Tracer()
        self._n_calls = 0
        # 本次运行自己的成本累计（不读 CostTracker 的全局当日累计——那是
        # 跨运行的日账，不是"这一次"的边界语义）。金额计算仍委托 CostTracker。
        self._run_cost_cny = 0.0
        self._closed = False

    def record_call(
        self,
        provider: str,
        input_tokens: int,
        output_tokens: int,
        *,
        role: str = "",
        span_name: Optional[str] = None,
        event_ref: Optional[str] = None,
    ) -> str:
        """记一次 LLM 调用：成本委托 CostTracker，span 委托 Tracer。

        返回 span_id。STUB 世界也记 span（可观测轨迹完整），但成本在
        ``cost()`` / 摘要里强制标为 Unavailable（不计真机成本）。
        """
        if self._closed:
            raise RuntimeError("RunContext 已 close，不接受新调用")
        span = self._tracer.start_span(
            span_name or f"llm:{role or provider}",
            trace_id=self.trace_id,
        )
        span.set_attribute("provider", provider)
        span.set_attribute("mode", self.mode.mode.value)
        if role:
            span.set_attribute("role", role)
        if event_ref is not None:
            span.set_event_log_ref(event_ref)
        # 金额计算委托 CostTracker（单一计算真相源），累计只记本次运行。
        self._run_cost_cny += self._cost.cost_cny(
            provider, input_tokens, output_tokens,
            self._cost.pricing, self._cost.usd_to_cny)
        span.end()
        self._n_calls += 1
        return span.span_id

    def cost(self) -> TriState[float]:
        """本次运行的成本（三态，禁止静默返回 0/None）。"""
        if self.mode.mode == RunMode.STUB:
            return unavailable("STUB 世界无真机成本（假输出不计真机账）")
        if self._n_calls == 0:
            return missing("本次运行尚无 LLM 调用")
        return some(self._run_cost_cny)

    def trace(self) -> TriState[str]:
        """本次运行的 trace_id（三态：有 span / 无 span 缺失）。"""
        if not self._tracer.get_spans():
            return missing("本次运行尚无 span")
        return some(self.trace_id)

    def close(self) -> RunSummary:
        """结束运行：写 run_context_closed 事件，返回可审计摘要。"""
        if self._closed:
            raise RuntimeError("RunContext 已 close，禁止重复关闭")
        self._closed = True
        cost = self.cost()
        summary = RunSummary(
            run_id=self.run_id,
            trace_id=self.trace_id,
            mode=self.mode.mode.value,
            mode_fingerprint=self.mode.fingerprint(),
            n_calls=self._n_calls,
            total_cost_cny=cost,
            n_spans=len(self._tracer.get_spans()),
        )
        self.event_log.append(
            flow_events.RUN_CONTEXT_CLOSED,
            summary.to_dict(),
            scope={"run_id": self.run_id},
        )
        return summary


def close_context(ctx: RunContext) -> RunSummary:
    """函数式收口（便于 with/try-finally 风格调用）。"""
    return ctx.close()


__all__ = [
    "RunContext", "RunSummary", "close_context",
]
