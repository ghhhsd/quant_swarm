"""Tracer 测试（v5.2：加"只引用不持有"断言）。

覆盖：
1. 创建 Span
2. 设置科研语义标签（关联锚点）
3. Span 结束与耗时
4. trace_id 传播
5. set_event_log_ref 指向权威事件
6. 回归测试：span 不作为权威存储
"""
import time

from quant_swarm.core.observability import Tracer, Span


def test_start_span():
    """创建 Span。"""
    tracer = Tracer()
    span = tracer.start_span("test_span")
    assert span.name == "test_span"
    assert len(span.trace_id) == 32
    assert len(span.span_id) == 16


def test_set_attribute():
    """设置科研语义标签（关联锚点）。"""
    tracer = Tracer()
    span = tracer.start_span("vag_gate")
    span.set_attribute("gate_decision", "rejected")
    span.set_attribute("rejection_reason", "fdr_failed")
    span.set_attribute("narrative_hash", "abc123")
    assert span.attributes["gate_decision"] == "rejected"
    assert span.attributes["rejection_reason"] == "fdr_failed"


def test_span_end():
    """Span 结束与耗时。"""
    tracer = Tracer()
    span = tracer.start_span("test")
    time.sleep(0.01)
    span.end()
    assert span.end_time is not None
    assert span.duration_ms() > 0


def test_trace_id_propagation():
    """trace_id 跨 Span 传播。"""
    tracer = Tracer()
    parent = tracer.start_span("parent")
    child = tracer.start_span("child", trace_id=parent.trace_id,
                              parent_span_id=parent.span_id)
    assert child.trace_id == parent.trace_id
    assert child.parent_span_id == parent.span_id


def test_set_event_log_ref():
    """set_event_log_ref 指向权威事件（v5.2）。"""
    tracer = Tracer()
    span = tracer.start_span("vag_gate")
    span.set_event_log_ref("event_hash_abc123")
    assert span.event_log_ref == "event_hash_abc123"


def test_span_does_not_hold_authority():
    """回归测试：span 只携带关联锚点，不作为权威存储（v5.2）。"""
    tracer = Tracer()
    span = tracer.start_span("vag_gate")
    span.set_attribute("gate_decision", "rejected")
    span.set_event_log_ref("event_hash_abc123")
    # span 上的 attribute 是关联锚点，不是权威记录
    # 权威记录在 event_log，通过 event_log_ref 指向
    assert span.event_log_ref is not None
    # 文档字符串应明确声明"只引用不持有"
    # G6：真相源已迁 qledger，旧路径是 shim；读真相源模块的 doc。
    import importlib
    mod = importlib.import_module("qledger.observability.tracer")
    doc = mod.__doc__ or ""
    assert "只引用不持有" in doc or "不持有" in doc