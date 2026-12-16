"""Q110 方案 C：治理入口接线 + oos_ic 数据源就绪守卫。

可失败断言 + 负向对照：
- oos_ic=None → IC 判据整条禁用，只用 sharpe；绝不把缺数据当 0（否则
  ACTIVE 因子因 0<0.02 全被误判 WATCH）。
- 显式 oos_ic → 判据与旧版一致（零行为变更）。
- 治理入口从事件流重建在池因子清单（manager._states 无 rebuild）。
- 同一 observation_ref（确定性 window key）重复 → 不重复迁移。
- 事件 payload 带 oos_ic_available 标志供审计。
"""
import pytest

from qledger import events as flow_events
from qledger.event_log import SqliteEventLog
from qledger.memory.factor_memory import FactorState
from qagents.l6_skillstore.factor_lifecycle import FactorLifecycleManager
from qagents.l6_skillstore.oos_observation import (
    ObservationBoundaryError, build_observation_payload,
)
from qagents.l6_skillstore.lifecycle_review import (
    ObservationInput, observation_key, rebuild_in_pool_from_events,
    review_cycle,
)


def _log(tmp_path) -> SqliteEventLog:
    return SqliteEventLog(str(tmp_path / "ev.db"))


def _promote(log, fid):
    lc = FactorLifecycleManager(log)
    lc.register(fid)
    lc.promote(fid)
    return lc


# ---------------------------------------------------------------- 就绪守卫
def test_missing_ic_does_not_trigger_watch_on_good_sharpe(tmp_path):
    """核心：oos_sharpe 好 + IC 缺数据 → 保持 ACTIVE，不误判 WATCH。

    负向对照：若把缺数据当 0.0，旧判据 0<0.02 会判 WATCH——本测试锁死
    这个回归。
    """
    log = _log(tmp_path)
    lc = _promote(log, "f-good")
    assert lc.get_state("f-good") == FactorState.ACTIVE
    before_events = len(log.query(flow_events.FACTOR_STATE_TRANSITION))
    lc.update_state("f-good", oos_sharpe=0.85, oos_ic=None)
    assert lc.get_state("f-good") == FactorState.ACTIVE, \
        "IC 缺数据时高 sharpe 因子被误判 WATCH（伪值污染判据）"
    # 状态未变 → 不应新增 FACTOR_STATE_TRANSITION（FSM 只在迁移时写审计事件）
    after_events = len(log.query(flow_events.FACTOR_STATE_TRANSITION))
    assert after_events == before_events


def test_missing_ic_transition_marks_available_false(tmp_path):
    """IC 缺数据但状态确实迁移（低 sharpe→WATCH）时，payload 标 available=False。"""
    log = _log(tmp_path)
    lc = _promote(log, "f-mark")
    lc.update_state("f-mark", oos_sharpe=0.1, oos_ic=None)
    assert lc.get_state("f-mark") == FactorState.WATCH
    evs = log.query(flow_events.FACTOR_STATE_TRANSITION,
                    filter={"fid": "f-mark"})
    last = evs[-1].payload
    assert last["oos_ic"] is None
    assert last["oos_ic_available"] is False
    assert "unavailable" in last["reason"]


def test_missing_ic_still_uses_sharpe_to_watch(tmp_path):
    """IC 缺数据时 sharpe 判据仍生效：低 sharpe → WATCH。"""
    log = _log(tmp_path)
    lc = _promote(log, "f-low")
    lc.update_state("f-low", oos_sharpe=0.12, oos_ic=None)
    assert lc.get_state("f-low") == FactorState.WATCH


def test_explicit_ic_keeps_legacy_behavior(tmp_path):
    """显式 IC → 与旧版判据一致（零行为变更）。"""
    log = _log(tmp_path)
    lc = _promote(log, "f-ic")
    lc.update_state("f-ic", oos_sharpe=0.9, oos_ic=0.001)
    assert lc.get_state("f-ic") == FactorState.WATCH, "显式低 IC 应判 WATCH"
    evs = log.query(flow_events.FACTOR_STATE_TRANSITION,
                    filter={"fid": "f-ic"})
    assert evs[-1].payload["oos_ic_available"] is True
    assert evs[-1].payload["oos_ic"] == 0.001


def test_missing_ic_preserves_record_value(tmp_path):
    """IC 缺数据时投影保留上次值，不用 None 污染。"""
    log = _log(tmp_path)
    lc = _promote(log, "f-preserve")
    lc.update_state("f-preserve", oos_sharpe=0.9, oos_ic=0.5)
    before = lc._states["f-preserve"].oos_ic
    lc.update_state("f-preserve", oos_sharpe=0.9, oos_ic=None)
    assert lc._states["f-preserve"].oos_ic == before == 0.5


# ---------------------------------------------------------------- 观察事件 payload
def test_observation_payload_allows_missing_ic():
    p = build_observation_payload(
        fid="f1", window_start="2025-01-02", window_end="2025-06-30",
        oos_sharpe=0.4, oos_ic=None, panel_fingerprint="fp",
    )
    assert p["oos_ic"] is None
    assert p["oos_ic_available"] is False


def test_observation_payload_rejects_empty_fid():
    with pytest.raises(ObservationBoundaryError):
        build_observation_payload(
            fid="", window_start="s", window_end="e",
            oos_sharpe=0.4, panel_fingerprint="fp",
        )


# ---------------------------------------------------------------- 治理入口
def test_rebuild_in_pool_from_events(tmp_path):
    log = _log(tmp_path)
    lc = FactorLifecycleManager(log)
    lc.register("a"); lc.promote("a")
    lc.register("b"); lc.promote("b"); lc.retire("b")
    transitions = log.query(flow_events.FACTOR_STATE_TRANSITION)
    pool = rebuild_in_pool_from_events(transitions)
    assert "a" in pool and pool["a"] == "active"
    assert "b" not in pool, "RETIRED 因子不应在在池清单"


def test_review_cycle_advances_and_writes_observation(tmp_path):
    log = _log(tmp_path)
    _promote(log, "f-review")
    obs = ObservationInput(
        fid="f-review", window_start="2025-01-02", window_end="2025-06-30",
        oos_sharpe=0.15, panel_fingerprint="fp-1",  # IC 缺省 → 只用 sharpe
    )
    lc = FactorLifecycleManager(log)
    lc.register("f-review"); lc.promote("f-review")
    out = review_cycle(manager=lc, event_log=log, observations=[obs],
                       run_id="review-run-1")
    assert len(out.advanced) == 1
    assert out.advanced[0]["oos_ic_available"] is False
    assert out.advanced[0]["to_state"] == "watch"  # sharpe 0.15<0.3
    assert log.query(flow_events.FACTOR_OOS_OBSERVATION), "观察事件应落库"


def test_review_cycle_dedup_same_window(tmp_path):
    """同一 observation_ref（窗口 key）重复 → 只迁移一次。"""
    log = _log(tmp_path)
    lc = FactorLifecycleManager(log)
    lc.register("f-dedup"); lc.promote("f-dedup")
    obs = ObservationInput(
        fid="f-dedup", window_start="s1", window_end="e1",
        oos_sharpe=0.1, panel_fingerprint="fp",
    )
    out1 = review_cycle(manager=lc, event_log=log, observations=[obs],
                        run_id="r1")
    out2 = review_cycle(manager=lc, event_log=log, observations=[obs],
                        run_id="r2")  # 换 run 但同窗口 → 仍去重
    assert len(out1.advanced) == 1
    assert len(out2.skipped_duplicate) == 1
    assert len(out2.advanced) == 0
    # 负向对照：只有一条 FACTOR_OOS_OBSERVATION 落库
    assert len(log.query(flow_events.FACTOR_OOS_OBSERVATION)) == 1


def test_observation_key_stable_and_distinct():
    k1 = observation_key(fid="f", window_start="s", window_end="e",
                         panel_fingerprint="fp")
    k2 = observation_key(fid="f", window_start="s", window_end="e",
                         panel_fingerprint="fp")
    k3 = observation_key(fid="f", window_start="s2", window_end="e",
                         panel_fingerprint="fp")
    assert k1 == k2 and k1 != k3
    with pytest.raises(ObservationBoundaryError):
        observation_key(fid="", window_start="s", window_end="e",
                        panel_fingerprint="fp")
