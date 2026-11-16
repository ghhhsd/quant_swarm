"""Orchestrator（v5.1：Saga + CircuitBreaker + Bulkhead）。

关键设计：
1. 保留 L0–L7 科研管线为显式节点（不被 saga 吞掉）
2. Saga 补偿用"追加补偿事件"，不叫"回滚"
3. CircuitBreaker + Bulkhead 只在真并发时才启用
"""
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional

from core.event_log import EventLog, GLOBAL_EVENT_LOG


class StepStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    COMPENSATED = "compensated"
    FAILED = "failed"


@dataclass
class SagaStep:
    name: str
    action: Callable
    compensation: Optional[Callable] = None
    status: StepStatus = StepStatus.PENDING


class SagaExecutor:
    """Saga 执行器（补偿用"追加补偿事件"，不叫"回滚"）。"""

    def __init__(self, event_log: Optional[EventLog] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self._steps: List[SagaStep] = []

    def add_step(self, name: str, action: Callable,
                 compensation: Optional[Callable] = None) -> "SagaExecutor":
        self._steps.append(SagaStep(name, action, compensation))
        return self

    def execute(self, context: Dict[str, Any]) -> Dict[str, Any]:
        completed: List[SagaStep] = []
        for step in self._steps:
            step.status = StepStatus.RUNNING
            try:
                context = step.action(context)
                step.status = StepStatus.COMPLETED
                completed.append(step)
            except Exception as e:
                step.status = StepStatus.FAILED
                self.event_log.append("saga_step_failed", {
                    "step": step.name, "error": str(e),
                })
                # 逆序追加补偿事件（不删已写入的事件）
                for s in reversed(completed):
                    if s.compensation:
                        try:
                            s.compensation(context)
                            s.status = StepStatus.COMPENSATED
                            self.event_log.append("saga_step_compensated", {
                                "step": s.name,
                                "note": "追加补偿事件（不删原事件）",
                            })
                        except Exception as ce:
                            self.event_log.append(
                                "saga_compensation_failed", {
                                    "step": s.name, "error": str(ce),
                                })
                raise
        return context


class CircuitBreaker:
    """熔断器。"""

    def __init__(self, failure_threshold: int = 5,
                 recovery_timeout: float = 60.0):
        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self._failures = 0
        self._open = False
        self._opened_at = 0.0

    def is_open(self) -> bool:
        import time
        if self._open:
            if time.time() - self._opened_at > self.recovery_timeout:
                self._open = False
                self._failures = 0
                return False
            return True
        return False

    def record_success(self) -> None:
        self._failures = 0

    def record_failure(self) -> None:
        import time
        self._failures += 1
        if self._failures >= self.failure_threshold:
            self._open = True
            self._opened_at = time.time()


class Bulkhead:
    """Bulkhead（Agent 级资源隔离）。"""

    def __init__(self, max_concurrent: int = 4):
        import threading
        self.max_concurrent = max_concurrent
        self._semaphore = threading.Semaphore(max_concurrent)

    def acquire(self) -> bool:
        return self._semaphore.acquire(blocking=False)

    def release(self) -> None:
        self._semaphore.release()


class Orchestrator:
    """蜂群编排器（保留 L0–L7 科研管线为显式节点）。"""

    def __init__(self,
                 agent_registry=None,
                 session_manager=None,
                 skill_registry=None,
                 tool_registry=None,
                 event_log: Optional[EventLog] = None):
        self.agent_registry = agent_registry
        self.session_manager = session_manager
        self.skill_registry = skill_registry
        self.tool_registry = tool_registry
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self.circuit_breaker = CircuitBreaker()
        self._bulkheads: Dict[str, Bulkhead] = {}

    def get_bulkhead(self, agent_role: str) -> Bulkhead:
        if agent_role not in self._bulkheads:
            self._bulkheads[agent_role] = Bulkhead(max_concurrent=4)
        return self._bulkheads[agent_role]

    def run_research_cycle(self, session_id: str,
                           context: Dict[str, Any]) -> Dict[str, Any]:
        """
        跑一轮研究循环（Saga 编排）。

        关键：L0–L7 科研管线保留为显式节点，不被 saga 吞掉。
        """
        saga = SagaExecutor(self.event_log)

        # 显式科研节点（不是 run_gate 黑盒）
        saga.add_step("l0_check_budget", self._l0_check_budget)
        saga.add_step("l1_narrative_gate", self._l1_narrative_gate)
        saga.add_step("l2_agent_coding", self._l2_agent_coding)
        saga.add_step("l4_sandbox_check", self._l4_sandbox_check)
        saga.add_step("l5_vag_gate", self._l5_vag_gate)
        saga.add_step("l6_factor_memory", self._l6_factor_memory)
        saga.add_step("l3_elite_pool", self._l3_elite_pool)

        return saga.execute(context)

    # 以下节点为桩，真实实现调用各层
    def _l0_check_budget(self, ctx):
        return ctx

    def _l1_narrative_gate(self, ctx):
        return ctx

    def _l2_agent_coding(self, ctx):
        return ctx

    def _l4_sandbox_check(self, ctx):
        return ctx

    def _l5_vag_gate(self, ctx):
        return ctx

    def _l6_factor_memory(self, ctx):
        return ctx

    def _l3_elite_pool(self, ctx):
        return ctx