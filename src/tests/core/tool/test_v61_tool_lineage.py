"""v6.1 工具层 P0 断言套件（含负向对照）。

覆盖第三方六把刀在 tools 层的实例：
1. purity 二分与 effectful 默认保守
2. pure 重放 = 重算；effectful 三选一可重放语义
3. 工具调用事件化（tool_invoked / tool_completed / 固化结果）
4. 聚合工具内部试验数经 trial_counter 系统派生进 N，工具不得自报
5. 实现哈希 / 依赖 / 数据快照变化进指纹（version 非充分）
6. PIT / holdout 参数级 invariant 绕过白名单也拦
7. 基础设施失败归 TOOL_INFRA 且不计 N
8. MCP 请求/响应落事件流，外部隐状态注册期拒绝
"""
import pytest

from qledger import events as ev
from qledger.event_log import SqliteEventLog
from qledger.trial_counter import SearchBatchCounter
from qagents.tool.pit_guard import PITGuard
from qagents.tool.contract import ToolContract, ToolPermission, ToolPurity, ToolReplayPolicy
from qagents.tool.executor import ToolExecutor
from qagents.tool.registry import ToolRegistry
from qagents.tool.fingerprint import compute_tool_fingerprint
from qagents.l1_favor.failure import FailureType


def _setup(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    return log, ToolRegistry(log), SearchBatchCounter(log)


def _contract(name="t", handler=None, **kwargs):
    base = dict(
        name=name, description="test tool",
        input_schema={"required": ["x"]},
        output_schema={"type": "number"},
        permission=ToolPermission.EXECUTE,
        handler=handler or (lambda x: x * 2),
    )
    base.update(kwargs)
    return ToolContract(**base)


def _types(log, name):
    return [e.event_type for e in log.events if e.event_type == name]


# ----------------------------------------------------------------------
# 刀一：purity 二分与可重放语义
# ----------------------------------------------------------------------
def test_default_is_effectful_and_unreplayable(tmp_path):
    log, registry, counter = _setup(tmp_path)
    tool = _contract()
    assert tool.purity == ToolPurity.EFFECTFUL
    assert tool.replay_policy == ToolReplayPolicy.UNREPLAYABLE
    registry.register(tool)
    executed = SqliteEventLog(str(tmp_path / "events.jsonl"))
    registered = [e for e in executed.events
                  if e.event_type == "tool_registered"][0]
    assert registered.payload["purity"] == "effectful"
    assert registered.payload["replay_policy"] == "unreplayable"


def test_pure_replay_recomputes_and_never_reuses_stale_result(tmp_path):
    log, registry, counter = _setup(tmp_path)
    calls = []

    def handler(x):
        calls.append(x)
        return x * 10 + len(calls)
    registry.register(_contract(
        handler=handler, purity=ToolPurity.PURE,
        replay_policy=ToolReplayPolicy.IDEMPOTENT_KEY))
    ex = ToolExecutor(registry, event_log=log, trial_counter=counter)

    first = ex.execute("t", {"x": 1}, trace_id="a")
    second = ex.execute("t", {"x": 1}, trace_id="b", replay=True)
    assert first.ok and second.ok
    assert first.output == 11 and second.output == 12
    assert second.output != first.output
    assert len(calls) == 2, "pure 重放必须重算，不得复用旧结果"
    assert second.replay_skipped is True
    skipped = [e for e in log.events
               if e.event_type == ev.TOOL_REPLAY_SKIPPED][0]
    assert skipped.payload["reason"] == "pure_recomputed"


def test_effectful_unreplayable_replay_is_rejected(tmp_path):
    log, registry, counter = _setup(tmp_path)
    calls = []

    def handler(x):
        calls.append(x)
        return x

    registry.register(_contract(handler=handler))
    ex = ToolExecutor(registry, event_log=log, trial_counter=counter)
    first = ex.execute("t", {"x": 1}, trace_id="a")
    replayed = ex.execute("t", {"x": 1}, trace_id="b", replay=True)

    assert first.ok and not replayed.ok
    assert len(calls) == 1, "不可重放工具在重放路径不得再次执行副作用"
    rejected = [e for e in log.events
                if e.event_type == ev.TOOL_REPLAY_REJECTED][0]
    assert rejected.payload["reason"] == "unreplayable"


def test_executed_record_replay_reads_back_frozen_result(tmp_path):
    log, registry, counter = _setup(tmp_path)
    calls = []

    def handler(x):
        calls.append(x)
        return {"value": x, "run": len(calls)}

    registry.register(_contract(
        handler=handler, replay_policy=ToolReplayPolicy.EXECUTED_RECORD))
    ex = ToolExecutor(registry, event_log=log, trial_counter=counter)
    first = ex.execute("t", {"x": 7}, trace_id="a")
    replayed = ex.execute("t", {"x": 7}, trace_id="b", replay=True)

    assert first.ok and replayed.ok
    assert replayed.output == first.output, "应读回事件流固化的结果"
    assert len(calls) == 1
    skipped = [e for e in log.events
               if e.event_type == ev.TOOL_REPLAY_SKIPPED][0]
    hashes = {e.content_hash for e in log.events}
    assert skipped.payload["source_event_hash"] in hashes


def test_idempotent_key_replay_executes_again_with_full_audit(tmp_path):
    log, registry, counter = _setup(tmp_path)
    calls = []

    def handler(x):
        calls.append(x)
        return x

    registry.register(_contract(
        handler=handler, replay_policy=ToolReplayPolicy.IDEMPOTENT_KEY))
    ex = ToolExecutor(registry, event_log=log, trial_counter=counter)
    ex.execute("t", {"x": 1}, trace_id="a")
    replayed = ex.execute("t", {"x": 1}, trace_id="b", replay=True)
    assert replayed.ok and len(calls) == 2
    assert len(_types(log, ev.TOOL_INVOKED)) == 2


# ----------------------------------------------------------------------
# 刀二：聚合工具的内部试验数
# ----------------------------------------------------------------------
def test_aggregate_tool_trials_derived_by_system_not_self_reported(tmp_path):
    log, registry, counter = _setup(tmp_path)

    def handler(x):
        # 工具试图自报 N；必须被忽略
        return {"counted_in_n": False, "n_trials": 999}

    tool = _contract(handler=handler, internal_trials=3)
    registry.register(tool)
    ex = ToolExecutor(registry, event_log=log, trial_counter=counter)
    result = ex.execute("t", {"x": 1}, trace_id="n1")
    assert result.ok and len(result.trial_hids) == 3

    accounting = [e for e in log.events
                  if e.event_type == ev.TOOL_TRIAL_ACCOUNTING][0]
    assert accounting.payload["source"] == "contract_declared"
    assert accounting.payload["self_reported_ignored"] is True
    assert accounting.payload["declared_trials"] == 3
    assert counter.get_n(accounting.payload["batch_id"]) == 3, (
        "工具内部搜索的 3 次试验必须进 FDR 分母")


def test_tool_without_internal_trials_does_not_count_n(tmp_path):
    """负向对照：普通工具调用不得凭空增加 N。"""
    log, registry, counter = _setup(tmp_path)
    registry.register(_contract())
    ex = ToolExecutor(registry, event_log=log, trial_counter=counter)
    ex.execute("t", {"x": 1}, trace_id="n0")
    assert all(counter.get_n(b) == 0 for b in counter.get_batch_ids())


# ----------------------------------------------------------------------
# 刀三：工具指纹（version 必要非充分）
# ----------------------------------------------------------------------
def test_impl_hash_change_updates_fingerprint_at_same_version(tmp_path):
    a = _contract(handler=lambda x: x * 2, version=1, impl_hash="impl-a")
    b = _contract(handler=lambda x: x * 2, version=1, impl_hash="impl-b")
    fa = compute_tool_fingerprint(a, {"x": 1})
    fb = compute_tool_fingerprint(b, {"x": 1})
    assert fa.version == fb.version == 1
    assert fa.combined_hash != fb.combined_hash


def test_dependency_and_snapshot_versions_enter_fingerprint():
    a = _contract(dependency_versions={"numpy": "1.26"},
                  data_snapshot_version="snap-1")
    b = _contract(dependency_versions={"numpy": "2.0"},
                  data_snapshot_version="snap-1")
    c = _contract(dependency_versions={"numpy": "1.26"},
                  data_snapshot_version="snap-2")
    fa = compute_tool_fingerprint(a, {"x": 1}).combined_hash
    assert fa != compute_tool_fingerprint(b, {"x": 1}).combined_hash
    assert fa != compute_tool_fingerprint(c, {"x": 1}).combined_hash


# ----------------------------------------------------------------------
# 刀四：参数级 PIT / holdout 守卫
# ----------------------------------------------------------------------
def test_future_as_of_is_rejected_before_handler_runs(tmp_path):
    log, registry, counter = _setup(tmp_path)
    calls = []
    registry.register(_contract(handler=lambda x: calls.append(x) or x))
    ex = ToolExecutor(
        registry, event_log=log, trial_counter=counter,
        pit_guard=PITGuard(as_of="2024-01-01"))

    result = ex.execute("t", {"x": 1, "as_of": "2024-06-01"}, trace_id="pit")
    assert not result.ok and "未来数据" in result.error
    assert calls == [], "守卫必须在 handler 执行前确定性拒绝"
    violation = [e for e in log.events
                 if e.event_type == ev.TOOL_PIT_VIOLATION][0]
    assert violation.payload["decision"] == "deterministic_reject"


def test_holdout_partition_blocked_unless_authorized(tmp_path):
    log, registry, counter = _setup(tmp_path)
    calls = []

    def handler(x, **kwargs):
        calls.append(x)
        return x

    registry.register(_contract(handler=handler))
    ex = ToolExecutor(registry, event_log=log, trial_counter=counter)

    blocked = ex.execute("t", {"x": 1, "partition": "holdout_2024"},
                         trace_id="h1", requester="narrator")
    assert not blocked.ok and "holdout" in blocked.error
    allowed = ex.execute("t", {"x": 1, "partition": "holdout_2024"},
                         trace_id="h2", requester="final_eval")
    assert allowed.ok
    assert len(calls) == 1, "未授权访问不得触达真实数据工具"


# ----------------------------------------------------------------------
# 刀五：基础设施失败不计 N
# ----------------------------------------------------------------------
def test_infra_failure_is_tool_infra_and_does_not_count_n(tmp_path):
    log, registry, counter = _setup(tmp_path)

    def boom(x):
        raise TimeoutError("外部行情源超时")

    registry.register(_contract(handler=boom, internal_trials=2))
    ex = ToolExecutor(registry, event_log=log, trial_counter=counter)
    result = ex.execute("t", {"x": 1}, trace_id="fail")

    assert not result.ok
    assert result.failure_type == FailureType.TOOL_INFRA.value
    assert all(counter.get_n(b) == 0 for b in counter.get_batch_ids())
    failure = [e for e in log.events
               if e.event_type == ev.TOOL_INFRA_FAILURE][0]
    assert failure.payload["counted_in_n"] is False
    assert ev.TOOL_COMPLETED not in _types(log, ev.TOOL_COMPLETED)


# ----------------------------------------------------------------------
# 刀六：MCP 边界
# ----------------------------------------------------------------------
def test_mcp_hidden_state_rejected_at_registration(tmp_path):
    log, registry, counter = _setup(tmp_path)
    with pytest.raises(ValueError, match="隐状态"):
        registry.register(_contract(is_mcp=True, external_stateful=True))
    assert ev.MCP_HIDDEN_STATE_REJECTED in _types(
        log, ev.MCP_HIDDEN_STATE_REJECTED)


def test_mcp_call_writes_request_and_response_events(tmp_path):
    log, registry, counter = _setup(tmp_path)
    registry.register(_contract(is_mcp=True))
    ex = ToolExecutor(registry, event_log=log, trial_counter=counter)
    result = ex.execute("t", {"x": 1}, trace_id="mcp")
    assert result.ok
    audited = [e for e in log.events
               if e.event_type == ev.MCP_CALL_AUDITED][0]
    hashes = {e.content_hash for e in log.events}
    assert audited.payload["request_event_hash"] in hashes
    assert audited.payload["response_event_hash"] in hashes
    assert audited.payload["response_hash"]


def test_tool_events_keep_hash_chain_intact(tmp_path):
    """负向对照：工具事件也必须服从 append-only 哈希链。"""
    path = tmp_path / "events.jsonl"
    log, registry, counter = _setup(tmp_path)
    registry.register(_contract(internal_trials=2))
    ex = ToolExecutor(registry, event_log=log, trial_counter=counter)
    ex.execute("t", {"x": 1}, trace_id="chain")
    assert SqliteEventLog(str(path)).verify_chain_from_file() == []
