"""DSL 执行层双态延伸测试（v2 §7 阶段 3 延伸）。

核心不变量（可失败断言 + 负向对照）：
1. 每个执行结果自证来自哪个世界（run_mode + 指纹），三个返回路径都打标。
2. STUB 结果不得计入 N / promotion（assert_execution_countable 抛错）。
3. execution_trial_mode 喂 trial_counter 时 STUB 自动 counted_in_n=False，
   无需调用方自己判断——防未来新调用点忘记守卫。
4. 跨世界结果不可比（对齐实验锚点）。
5. 缺省 REAL 保持向后兼容。
"""
from __future__ import annotations

import numpy as np
import pytest

from quant_swarm.core.executor import ExecutorResult
from quant_swarm.core.runmode import (
    RunMode, RuntimeMode, ModeViolationError,
    assert_execution_countable, execution_trial_mode,
    assert_same_execution_world,
)
from quant_swarm.core.stats.trial_counter import (
    SearchBatchCounter, ScreeningLevel,
)
from quant_swarm.main_tier.l4_sandbox import SandboxLayer


def _stub_mode() -> RuntimeMode:
    return RuntimeMode(mode=RunMode.STUB)


def _real_mode() -> RuntimeMode:
    return RuntimeMode(mode=RunMode.REAL)


def _panel() -> dict:
    return {"returns": np.array([0.01, -0.02, 0.03] * 20, dtype=float)}


# ---------------------------------------------------------------------------
# 1. 执行结果携带世界标记（所有返回路径）
# ---------------------------------------------------------------------------
def test_success_result_tagged_stub():
    sandbox = SandboxLayer(runtime_mode=_stub_mode())
    result = sandbox.execute("ts_mean(returns, 3)", _panel())
    assert result.run_mode == "stub"
    assert result.run_mode_fingerprint == _stub_mode().fingerprint()


def test_success_result_tagged_real():
    sandbox = SandboxLayer(runtime_mode=_real_mode())
    result = sandbox.execute("ts_mean(returns, 3)", _panel())
    assert result.run_mode == "real"


def test_dsl_fail_path_also_tagged():
    """check 失败路径也必须打标——否则失败结果可能绕过世界判定。"""
    sandbox = SandboxLayer(runtime_mode=_stub_mode())
    result = sandbox.execute("__import__('os')", {"returns": None})
    assert not result.ok
    assert result.run_mode == "stub", "失败路径也必须携带世界标记"


def test_default_is_real_backward_compatible():
    sandbox = SandboxLayer()  # 不传 runtime_mode
    result = sandbox.execute("ts_mean(returns, 3)", _panel())
    assert result.run_mode == "real", "缺省 REAL 保持既有调用零改动"


# ---------------------------------------------------------------------------
# 2. N / promotion 守卫
# ---------------------------------------------------------------------------
def test_stub_result_not_countable():
    result = ExecutorResult(ok=True, mode="subprocess", run_mode="stub")
    with pytest.raises(ModeViolationError, match="不得计入 N"):
        assert_execution_countable(result)


def test_real_result_countable():
    result = ExecutorResult(ok=True, mode="subprocess", run_mode="real")
    assert_execution_countable(result)  # 不抛


def test_untagged_result_rejected():
    """无 run_mode 标记 → 拒绝（防桩结果静默混进真机 N）。"""
    result = ExecutorResult(ok=True, mode="subprocess", run_mode="")
    with pytest.raises(ModeViolationError, match="未携带"):
        assert_execution_countable(result)


def test_illegal_mode_rejected():
    result = ExecutorResult(ok=True, mode="subprocess", run_mode="auto")
    with pytest.raises(ModeViolationError, match="非法"):
        execution_trial_mode(result)


# ---------------------------------------------------------------------------
# 3. 端到端：喂 trial_counter 自动不计 N
# ---------------------------------------------------------------------------
def test_stub_trial_mode_not_counted_in_n(tmp_path):
    from quant_swarm.core.event_log import SqliteEventLog

    stub_result = ExecutorResult(ok=True, mode="subprocess", run_mode="stub")
    real_result = ExecutorResult(ok=True, mode="subprocess", run_mode="real")

    counter = SearchBatchCounter(event_log=SqliteEventLog(str(tmp_path / "e.jsonl")))
    # execution_trial_mode 直接产出合规的 mode，调用方无需判断世界
    counter.record("b", "stub-hid", ScreeningLevel.BACKTESTED,
                   net_sharpe=99.0, n_obs=100,
                   mode=execution_trial_mode(stub_result))
    counter.record("b", "real-hid", ScreeningLevel.BACKTESTED,
                   net_sharpe=0.5, n_obs=100,
                   mode=execution_trial_mode(real_result))

    assert counter.get_n("b") == 1, (
        "STUB 世界 Sharpe=99 不得混入 N；只有真机那 1 次计入"
    )
    recs = counter.get_records("b")
    stub_rec = next(r for r in recs if r.hid == "stub-hid")
    assert stub_rec.counted_in_n is False


def test_real_trial_mode_counted(tmp_path):
    from quant_swarm.core.event_log import SqliteEventLog

    real_result = ExecutorResult(ok=True, mode="subprocess", run_mode="real")
    counter = SearchBatchCounter(event_log=SqliteEventLog(str(tmp_path / "e.jsonl")))
    counter.record("b", "h", ScreeningLevel.BACKTESTED,
                   net_sharpe=0.5, n_obs=100,
                   mode=execution_trial_mode(real_result))
    assert counter.get_n("b") == 1


# ---------------------------------------------------------------------------
# 4. 跨世界不可比
# ---------------------------------------------------------------------------
def test_cross_world_comparison_rejected():
    stub = ExecutorResult(ok=True, mode="subprocess", run_mode="stub")
    real = ExecutorResult(ok=True, mode="subprocess", run_mode="real")
    with pytest.raises(ModeViolationError, match="跨世界"):
        assert_same_execution_world(stub, real)


def test_same_world_comparison_ok():
    a = ExecutorResult(ok=True, mode="subprocess", run_mode="real")
    b = ExecutorResult(ok=True, mode="subprocess", run_mode="real")
    assert_same_execution_world(a, b)  # 不抛
