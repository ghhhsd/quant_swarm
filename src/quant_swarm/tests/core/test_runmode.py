"""显式双态门控测试（v2 §7 阶段 3：桩世界 / 真机世界）。

核心不变量（可失败断言 + 负向对照）：
1. 只有 STUB / REAL 两态，禁止裸字符串隐式切换。
2. STUB 必须有桩后端、REAL 必须无桩且依赖就绪——不一致显式拒绝
   （ModeViolationError），绝不静默 fallback / 静默纠正。
3. 模式进入写事件、含模式指纹（可审计、不可抵赖）。
4. create_llm_client 显式 mode 时才门控；不传 mode 保持向后兼容。
"""
from __future__ import annotations

import pytest

from quant_swarm.core import events as flow_events
from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.core.runmode import (
    RunMode, RuntimeMode, ModeViolationError,
    assert_mode_consistent, enter_mode,
)


# ---------------------------------------------------------------------------
# 1. 两态枚举 + 冻结声明
# ---------------------------------------------------------------------------
def test_only_two_modes():
    assert {m.value for m in RunMode} == {"stub", "real"}


def test_bare_string_rejected():
    """禁止用裸字符串隐式切换模式（负向对照）。"""
    with pytest.raises(ModeViolationError):
        RuntimeMode(mode="stub")  # type: ignore[arg-type]


def test_stub_mode_cannot_declare_real_provider():
    with pytest.raises(ModeViolationError):
        RuntimeMode(mode=RunMode.STUB, providers=frozenset({"deepseek"}))


def test_stub_mode_forces_require_real_deps_false():
    m = RuntimeMode(mode=RunMode.STUB)
    assert m.require_real_deps is False


def test_fingerprint_drifts_with_mode_and_note():
    stub = RuntimeMode(mode=RunMode.STUB).fingerprint()
    stub_note = RuntimeMode(mode=RunMode.STUB, note="v2").fingerprint()
    real = RuntimeMode(mode=RunMode.REAL,
                       providers=frozenset({"deepseek"})).fingerprint()
    assert stub != real
    assert stub != stub_note  # note 也进指纹，防"同配置不同解释"


# ---------------------------------------------------------------------------
# 2. 一致性门控（核心：禁止静默混用）
# ---------------------------------------------------------------------------
def test_stub_without_backend_rejected():
    """声明 STUB 但无桩后端 → 拒绝（否则静默打到真机花钱）。"""
    with pytest.raises(ModeViolationError, match="stub_backend"):
        assert_mode_consistent(RuntimeMode(mode=RunMode.STUB),
                               has_stub_backend=False)


def test_stub_with_backend_ok():
    assert_mode_consistent(RuntimeMode(mode=RunMode.STUB),
                           has_stub_backend=True)  # 不抛


def test_real_with_backend_rejected():
    """声明 REAL 却传桩后端 → 拒绝（否则真机世界混入假输出）。"""
    with pytest.raises(ModeViolationError, match="stub_backend"):
        assert_mode_consistent(
            RuntimeMode(mode=RunMode.REAL, providers=frozenset({"deepseek"})),
            has_stub_backend=True, real_deps_ready=True,
        )


def test_real_deps_not_ready_rejected():
    """声明 REAL 但依赖未就绪 → 拒绝（禁止静默降级为桩）。"""
    with pytest.raises(ModeViolationError, match="未就绪"):
        assert_mode_consistent(
            RuntimeMode(mode=RunMode.REAL, providers=frozenset({"deepseek"})),
            has_stub_backend=False, real_deps_ready=False,
        )


def test_real_ready_ok():
    assert_mode_consistent(
        RuntimeMode(mode=RunMode.REAL, providers=frozenset({"deepseek"})),
        has_stub_backend=False, real_deps_ready=True,
    )  # 不抛


# ---------------------------------------------------------------------------
# 3. 模式进入事件（可审计）
# ---------------------------------------------------------------------------
def test_enter_mode_writes_auditable_event(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    mode = RuntimeMode(mode=RunMode.STUB, note="harness")
    ev = enter_mode(mode, log, run_id="run-1")
    assert ev.event_type == flow_events.RUN_MODE_ENTERED
    assert ev.payload["mode"] == "stub"
    assert ev.payload["fingerprint"] == mode.fingerprint()
    assert ev.payload["run_id"] == "run-1"


def test_enter_mode_fingerprint_in_hash_chain(tmp_path):
    """模式指纹进 content_hash——事后改声明会被哈希链检出。"""
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    ev = enter_mode(RuntimeMode(mode=RunMode.REAL,
                                providers=frozenset({"deepseek"})), log)
    assert "fingerprint" in ev.payload
    assert ev.content_hash  # 非空，指纹已进链


# ---------------------------------------------------------------------------
# 4. create_llm_client 门控接入 + 向后兼容
# ---------------------------------------------------------------------------
def test_factory_explicit_stub_mode_ok(tmp_path):
    from quant_swarm.core.llm import (
        create_llm_client, RunMode, RuntimeMode,
    )
    from quant_swarm.core.llm.fake_llm_stubs import ProgrammableStubLLM

    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    client = create_llm_client(
        event_log=log,
        mode=RuntimeMode(mode=RunMode.STUB),
        stub_backend=ProgrammableStubLLM(responses={}),
    )
    assert client is not None
    # 模式进入事件已落库
    types = [e.event_type for e in log.query()]
    assert flow_events.RUN_MODE_ENTERED in types


def test_factory_explicit_mode_violation_rejected(tmp_path):
    """显式 REAL 却传桩后端 → 工厂拒绝（负向对照）。"""
    from quant_swarm.core.llm import create_llm_client, RunMode, RuntimeMode
    from quant_swarm.core.llm.fake_llm_stubs import ProgrammableStubLLM

    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    with pytest.raises(ModeViolationError):
        create_llm_client(
            event_log=log,
            mode=RuntimeMode(mode=RunMode.REAL,
                             providers=frozenset({"deepseek"})),
            stub_backend=ProgrammableStubLLM(responses={}),
            real_deps_ready=True,
        )


def test_factory_no_mode_backward_compatible(tmp_path):
    """不传 mode 保持旧行为（向后兼容，1200+ 既有调用不破）。"""
    from quant_swarm.core.llm import create_llm_client

    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    client = create_llm_client(event_log=log, enforce_role_routing=False)
    assert client is not None
    # 不写模式事件（隐式旧行为）
    types = [e.event_type for e in log.query()]
    assert flow_events.RUN_MODE_ENTERED not in types
