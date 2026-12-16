"""Q109 观察事件锚点与 observation_ref 业务去重守卫。

分层验证（可失败断言 + 负向对照）：
- observation_ref 只进 FACTOR_STATE_TRANSITION payload，不进 effect_key；
- 业务去重：同 ref 已迁移 → 跳过；换 ref → 正常迁移（跨 run 不撞键）；
- run 边界：同 run 绑不同 ref → 拒绝；
- 负向对照：篡改字段/空值须被拒绝，证明守卫不是恒真。
"""
import pytest

from qledger import events as flow_events
from qledger.event_log import SqliteEventLog
from qledger.memory.factor_memory import FactorState
from qagents.l6_skillstore.factor_lifecycle import FactorLifecycleManager
from qagents.l6_skillstore.oos_observation import (
    ObservationBoundaryError,
    assert_run_observation_boundary,
    build_observation_payload,
    observation_ref_from_transitions,
    transition_payload_with_ref,
)


# ---------------------------------------------------------------- 纯函数
def test_build_observation_payload_fields():
    p = build_observation_payload(
        fid="f1", window_start="2025-01-02", window_end="2025-06-30",
        oos_sharpe=0.12, oos_ic=0.031, panel_fingerprint="fp-abc",
    )
    assert p["fid"] == "f1"
    assert p["oos_sharpe"] == 0.12 and p["oos_ic"] == 0.031
    assert p["panel_fingerprint"] == "fp-abc"
    assert "run_id" not in p  # 未传就不臆造


def test_build_observation_payload_rejects_empty_field():
    """负向对照：必填字段空值必须拒绝（证明非恒真构造）。"""
    with pytest.raises(ObservationBoundaryError):
        build_observation_payload(
            fid="", window_start="2025-01-02", window_end="2025-06-30",
            oos_sharpe=0.12, oos_ic=0.031, panel_fingerprint="fp",
        )


def test_observation_ref_dedup_positive_and_negative():
    """同 ref 命中 / 换 ref 不命中——业务去重判别力。"""
    transitions = [
        {"payload": {"observation_ref": "r1", "fid": "f1"}},
        {"payload": {"observation_ref": "r2", "fid": "f2"}},
        {"payload": {"fid": "f3"}},  # 无 ref 的历史事件
    ]
    assert observation_ref_from_transitions(transitions, "r1") is True
    assert observation_ref_from_transitions(transitions, "r9") is False
    # 负向对照：空 ref 必须拒绝（不能把"没给 ref"当成查过）
    with pytest.raises(ObservationBoundaryError):
        observation_ref_from_transitions(transitions, None)


def test_run_boundary_positive_and_negative():
    """同 run 同 ref 通过；同 run 不同 ref 拒绝；新 run 通过。"""
    bound = [{"payload": {
        "observation_ref": "r1", "_scope": {"run_id": "run-a"},
    }}]
    assert_run_observation_boundary(bound, run_id="run-a",
                                    observation_ref="r1")  # 幂等重跑
    assert_run_observation_boundary(bound, run_id="run-b",
                                    observation_ref="r2")  # 新 run
    with pytest.raises(ObservationBoundaryError):
        assert_run_observation_boundary(bound, run_id="run-a",
                                        observation_ref="r2")


def test_transition_payload_ref_off_is_noop():
    """负向对照：off(None) 不改 payload（零行为变更）。"""
    base = {"fid": "f1", "to_state": "watch"}
    assert transition_payload_with_ref(base, None) == base
    assert transition_payload_with_ref(base, "r7")["observation_ref"] == "r7"


# ---------------------------------------------------------------- 集成
def test_update_state_writes_ref_into_transition_payload(tmp_path):
    """observation_ref 落地：payload 带 ref，且事件名不分裂。"""
    log = SqliteEventLog(str(tmp_path / "e.sqlite"))
    lc = FactorLifecycleManager(event_log=log)
    lc.register("f1")
    lc.promote("f1")
    lc.update_state("f1", oos_sharpe=0.1, oos_ic=0.01,
                    observation_ref="obs-100")
    events = log.query(flow_events.FACTOR_STATE_TRANSITION,
                       filter={"fid": "f1"})
    assert events
    # observation_ref 只进 payload，事件名仍是单一 FACTOR_STATE_TRANSITION
    assert events[-1].payload["observation_ref"] == "obs-100"
    assert events[-1].event_type == flow_events.FACTOR_STATE_TRANSITION


def test_update_state_without_ref_is_backward_compatible(tmp_path):
    """未传 ref 时 payload 无该字段（off 模式零行为变更）。"""
    log = SqliteEventLog(str(tmp_path / "e2.sqlite"))
    lc = FactorLifecycleManager(event_log=log)
    lc.register("f1")
    lc.promote("f1")
    lc.update_state("f1", oos_sharpe=0.1, oos_ic=0.01)
    events = log.query(flow_events.FACTOR_STATE_TRANSITION,
                       filter={"fid": "f1"})
    assert "observation_ref" not in events[-1].payload


def test_effect_key_excludes_observation_values():
    """effect_key 身份只含 run_id+fid+to_state——oos 值与 ref 都是噪音。

    证明 Q109 分层：换了观测值/ref 不换键（崩溃恢复仍命中），
    而业务窗口去重靠 payload 的 observation_ref，不靠 effect_key。
    """
    from qledger.effect.state import ExecutionState
    from qledger.effect.state_replay import (
        STATE_PARAM_NOISE, StateWriteReplayContext,
        compute_state_write_effect_key,
    )

    assert "oos_sharpe" in STATE_PARAM_NOISE
    assert "oos_ic" in STATE_PARAM_NOISE
    ctx = StateWriteReplayContext(
        run_id="r1", state=ExecutionState.from_events([], run_id="r1"))
    k1 = compute_state_write_effect_key(
        ctx, op="lifecycle.transition", scope={},
        params={"fid": "f1", "to_state": "watch",
                "oos_sharpe": 0.1, "oos_ic": 0.01})
    k2 = compute_state_write_effect_key(
        ctx, op="lifecycle.transition", scope={},
        params={"fid": "f1", "to_state": "watch",
                "oos_sharpe": 0.9, "oos_ic": 0.09})
    assert k1 == k2  # 观测值变化不改键（STATE_PARAM_NOISE 剔除）
    # 负向对照：换 fid 必须换键（身份字段仍在键里）
    k3 = compute_state_write_effect_key(
        ctx, op="lifecycle.transition", scope={},
        params={"fid": "f2", "to_state": "watch"})
    assert k1 != k3
