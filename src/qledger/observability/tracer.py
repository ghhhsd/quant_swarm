"""OpenTelemetry 风格 Tracer（v5.2：显式声明"只引用不持有"）。

关键约束（v5.2：OTel 红线）：
- OTel span 是 sampled、ephemeral、observability-tier 的。
- 科研语义的权威记录住 event_log（append-only），tracer 只携带
  指向该事件的关联 ID（event_log_ref），绝不作为权威存储。
- 任何"这因子凭什么被 FDR 拒"的审计问题，答案必须在 event_log，
  不在 trace 里。

v5.9 G5：新增 agent-hop span。每个 agent-hop 一个 span，
span 只挂 event_ref；协作轨迹可在观测面板上按图查看，权威数据仍住事件流。

出处：
- OpenTelemetry: https://opentelemetry.io/
- W3C Trace Context: https://www.w3.org/TR/trace-context/
"""
from dataclasses import dataclass, field
from typing import Dict, List, Optional
import threading
import time
import uuid


@dataclass
class Span:
    """Span（只引用不持有）。

    attributes 里的科研语义标签（如 gate_decision / rejection_reason /
    narrative_hash）只是关联锚点，不是权威记录。
    权威记录在 event_log，通过 event_log_ref 指向。
    """
    trace_id: str
    span_id: str
    name: str
    start_time: float
    end_time: Optional[float] = None
    attributes: Dict[str, str] = field(default_factory=dict)
    parent_span_id: Optional[str] = None
    # v5.2：指向 event_log 中权威事件的引用（span 只携带锚点）
    event_log_ref: Optional[str] = None

    def set_attribute(self, key: str, value: str) -> None:
        """设置关联锚点（非权威记录）。"""
        self.attributes[key] = str(value)

    def set_event_log_ref(self, ref: str) -> None:
        """设置指向 event_log 权威事件的引用（v5.2）。"""
        self.event_log_ref = ref

    def end(self) -> None:
        self.end_time = time.time()

    def duration_ms(self) -> float:
        if self.end_time is None:
            return 0.0
        return (self.end_time - self.start_time) * 1000


class Tracer:
    """Tracer（只引用不持有）。"""

    def __init__(self):
        self._spans: List[Span] = []
        self._lock = threading.Lock()  # Q135：并发 analyst 下 span 登记互斥

    def start_span(self, name: str,
                   trace_id: Optional[str] = None,
                   parent_span_id: Optional[str] = None) -> Span:
        span = Span(
            trace_id=trace_id or uuid.uuid4().hex,
            span_id=uuid.uuid4().hex[:16],
            name=name,
            start_time=time.time(),
            parent_span_id=parent_span_id,
        )
        with self._lock:
            self._spans.append(span)
        return span

    def start_agent_hop(self, hid: str, role: str,
                        trace_id: Optional[str] = None,
                        parent_span_id: Optional[str] = None) -> Span:
        """v5.9 G5：一次 agent-hop = 一个 span。

        span 只携带关联锚点（hid / role）与 event_log_ref；hop 的输入输出
        指纹、成功/失败与耗时都住事件流，trace 不持有权威数据。
        """
        span = self.start_span(
            f"agent_hop:{role}", trace_id=trace_id,
            parent_span_id=parent_span_id)
        span.set_attribute("hid", str(hid))
        span.set_attribute("agent_role", role)
        return span

    def get_spans(self) -> List[Span]:
        return list(self._spans)


_GLOBAL_TRACER = Tracer()


def get_tracer() -> Tracer:
    return _GLOBAL_TRACER
