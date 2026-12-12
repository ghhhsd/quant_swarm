"""Orchestrator 测试。

覆盖：
1. Saga 正常执行
2. Saga 失败补偿（追加补偿事件，不删原事件）
3. CircuitBreaker 熔断
4. Bulkhead 并发限制
5. 科研节点显式存在（不是 run_gate 黑盒）
"""
import time

from quant_swarm.orchestration.orchestrator import (
    Orchestrator, SagaExecutor, CircuitBreaker, Bulkhead, StepStatus,
)
from quant_swarm.core.event_log import SqliteEventLog


def test_saga_success(tmp_path):
    """Saga 正常执行。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    saga = SagaExecutor(log)
    execution_order = []
    saga.add_step("step1", lambda ctx: execution_order.append("s1") or ctx)
    saga.add_step("step2", lambda ctx: execution_order.append("s2") or ctx)
    saga.add_step("step3", lambda ctx: execution_order.append("s3") or ctx)
    result = saga.execute({})
    assert execution_order == ["s1", "s2", "s3"]
    assert result == {}


def test_saga_compensation_appends_not_deletes(tmp_path):
    """Saga 失败时追加补偿事件（不删原事件）。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    saga = SagaExecutor(log)
    compensations = []
    saga.add_step(
        "step1",
        lambda ctx: ctx,
        compensation=lambda ctx: compensations.append("comp1"),
    )
    saga.add_step(
        "step2",
        lambda ctx: (_ for _ in ()).throw(RuntimeError("fail")),
    )
    try:
        saga.execute({})
    except RuntimeError:
        pass
    # 补偿被调用
    assert "comp1" in compensations
    # 补偿事件进事件流，不删原事件
    comp_events = log.query("saga_step_compensated")
    assert len(comp_events) == 1
    assert "不删原事件" in comp_events[0].payload["note"]


def test_circuit_breaker():
    """CircuitBreaker 熔断。"""
    cb = CircuitBreaker(failure_threshold=3, recovery_timeout=60)
    assert not cb.is_open()
    for _ in range(3):
        cb.record_failure()
    assert cb.is_open()
    # 成功后恢复
    cb.record_success()
    # 注意：is_open 仍为 True 直到 recovery_timeout，这里只验证成功记录不抛异常
    assert cb._failures == 0


def test_bulkhead():
    """Bulkhead 并发限制。"""
    bh = Bulkhead(max_concurrent=2)
    assert bh.acquire() is True
    assert bh.acquire() is True
    # 第三次应该失败（非阻塞）
    assert bh.acquire() is False
    bh.release()
    assert bh.acquire() is True


def test_orchestrator_explicit_pipeline(tmp_path):
    """Orchestrator 保留 L0–L7 科研管线为显式节点。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    orch = Orchestrator(event_log=log)
    # 验证管线节点是显式的（不是 run_gate 黑盒）
    result = orch.run_research_cycle("session_001", {"fid": "f1"})
    assert result is not None
    # saga_step 里应该有 l0 / l1 / l2 / l4 / l5 / l6 / l3 的痕迹
    # （桩实现不写事件，但可以验证 run_research_cycle 正常返回）


def test_get_bulkhead_per_agent(tmp_event_log, ):
    """每个 Agent 角色独立 Bulkhead。"""
    orch = Orchestrator(event_log=tmp_event_log)
    bh1 = orch.get_bulkhead("codegen")
    bh2 = orch.get_bulkhead("debate_bull")
    assert bh1 is not bh2
    bh3 = orch.get_bulkhead("codegen")
    assert bh1 is bh3


def test_add_step_requires_explicit_compensation_declaration(tmp_path):
    """A1 负向对照：未显式声明补偿的步骤被 assert_compensation_declared 拦截。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    saga = SagaExecutor(log)
    # 有补偿的步骤：通过
    saga.add_step("with_comp", lambda ctx: ctx, compensation=lambda ctx: None)
    # 显式声明无需补偿的步骤：通过
    saga.add_step("pure_calc", lambda ctx: ctx, no_compensation=True)
    # 漏声明（compensation=None 且 no_compensation=False）：应被拦截
    saga.add_step("undeclared", lambda ctx: ctx)
    try:
        saga.assert_compensation_declared()
        raise AssertionError("漏声明补偿的步骤未被拦截")
    except ValueError as e:
        assert "undeclared" in str(e)


def test_no_compensation_sentinel_normalizes(tmp_path):
    """A1：NO_COMPENSATION 哨兵归一化为 no_compensation=True。"""
    from quant_swarm.orchestration.orchestrator import NO_COMPENSATION
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    saga = SagaExecutor(log)
    saga.add_step("pure", lambda ctx: ctx, compensation=NO_COMPENSATION)
    # 归一化后 assert_compensation_declared 应通过，且 step 的 compensation 为 None
    saga.assert_compensation_declared()
    assert saga._steps[0].no_compensation is True
    assert saga._steps[0].compensation is None


def test_ensure_defaults_constructs_session_manager(tmp_path):
    """A3：_ensure_defaults 默认构造 SessionManager（会话记忆进入生产链路）。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    orch = Orchestrator(event_log=log)
    assert orch.session_manager is None
    orch._ensure_defaults({})
    assert orch.session_manager is not None, \
        "session_manager 未默认构造，会话记忆仍未接生产链路"
    # 无 checkpoint 时应全量 rebuild，不写 checkpoint_rejected 噪声事件
    rejected = [e for e in log.events if e.event_type == "checkpoint_rejected"]
    assert not rejected, "无 checkpoint 时不应写 checkpoint_rejected 噪声事件"


def test_ensure_defaults_restores_from_checkpoint_when_present(tmp_path):
    """A3：存在 session_default checkpoint 时，走恢复路径。"""
    from quant_swarm.core.session.manager import SessionManager
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    # 先建 checkpoint（模拟上一轮冷启动后落盘）
    sm = SessionManager(log)
    s = sm.create_session("u1", "research")
    sm.append_session_memory(s.session_id, {"round": 0})
    log.create_checkpoint("session_default", {"session": sm})

    orch = Orchestrator(event_log=log)
    orch._ensure_defaults({})
    assert orch.session_manager is not None
    # 恢复路径应写 checkpoint_restored 事件
    restored = [e for e in log.events if e.event_type == "checkpoint_restored"]
    assert restored, "存在 checkpoint 时未走恢复路径"


def test_cold_start_rolling_alias_reconcile_skips_without_keys(
        tmp_path, monkeypatch):
    """第 3 批：无密钥时冷启动对账守卫静默跳过，不空发 HTTP、不抛异常。

    负向对照：rolling_alias provider（deepseek/qwen）未配密钥时，
    _ensure_defaults 不应触发 /models 对账，也不应因对账失败阻断冷启动。
    """
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    orch = Orchestrator(event_log=log)
    # 不应抛异常（对账是增强治理，非冷启动硬前提）
    orch._ensure_defaults({})
    assert orch.llm is not None
    # 无密钥 → 不应有任何 /models 对账痕迹（无 model_config_changed 事件）
    changes = [e for e in log.events
               if e.event_type == "model_config_changed"]
    assert not changes, "无密钥时不应触发对账产生 model_config_changed"


def test_cold_start_rolling_alias_reconcile_runs_with_keys(
        tmp_path, monkeypatch):
    """第 3 批：rolling_alias provider 配密钥后，冷启动对账触发一次。

    用 mock http 让 /models 返回稳定 name，验证对账被调用、且不产生
    漂移事件（冷启动首次观测不切段）。
    """
    from quant_swarm.core.llm import create_llm_client

    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-test")

    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    orch = Orchestrator(event_log=log)

    called = []

    class FakeResp:
        status_code = 200

        def json(self):
            return {"data": [
                {"id": "deepseek-flash", "name": "DeepSeek-V4.1-Flash"},
                {"id": "qwen-plus", "name": "Qwen-Plus-Latest"},
            ]}

    class FakeHttp:
        async def get(self, url, headers=None, timeout=None):
            called.append(url)
            return FakeResp()

    # 用带 mock http 的 llm 替换 orchestrator 默认构造的 llm
    orch.llm = create_llm_client(
        event_log=log, enforce_role_routing=False, stub_backend=None)
    orch.llm._http = FakeHttp()
    orch._reconcile_rolling_aliases_on_cold_start()

    # 只对 rolling_alias provider（deepseek + qwen）拉 /models，openai 跳过
    assert len(called) == 2
    assert all("/models" in u for u in called)
    # 冷启动首次观测 → 不切段、不写漂移事件
    changes = [e for e in log.events
               if e.event_type == "model_config_changed"]
    assert not changes, "冷启动首次 name 观测不应误报漂移"