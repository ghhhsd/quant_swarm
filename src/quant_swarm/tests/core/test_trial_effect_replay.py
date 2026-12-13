"""第 3 步 C 类 N 计数 Effect 拦截的可失败断言（Q81）。

负向对照覆盖：无 context（默认行为）、跨 run、换 impl_fp、换 mode、
同 hid 不同阶段（N 语义不可被破坏）、READ_ONLY 未命中。
"""
import pytest

from quant_swarm.core import events as flow_events
from quant_swarm.core.config import KernelConfig
from quant_swarm.core.effect import (
    RESUME, READ_ONLY, ExecutionState, TrialReplayContext, TrialReplayStop,
    compute_trial_effect_key, read_effect,
)
from quant_swarm.core.effect.trial_replay import (
    DEFAULT_TRIAL_IMPL_FP, TRIAL_OP, TrialEffectMeta,
)
from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.core.stats import ScreeningLevel
from quant_swarm.main_tier.l0_governance import GovernanceLayer

BATCH = "b_001"
HID = "h_factor_1"


def _make(tmp_path, *, run_id="r1", mode=RESUME, impl_fp=DEFAULT_TRIAL_IMPL_FP):
    log = SqliteEventLog(str(tmp_path / "events.db"))
    gov = GovernanceLayer(KernelConfig(), event_log=log)
    ctx = TrialReplayContext(
        run_id=run_id, state=ExecutionState(run_id=run_id),
        event_log=log, mode=mode, impl_fp=impl_fp,
    )
    gov.replay_context = ctx
    return gov, log, ctx


def _record(gov, *, hid=HID, level=ScreeningLevel.BACKTESTED,
            narrative="n1", policy="p1", sharpe=0.8, mode=None):
    kwargs = {}
    if mode is not None:
        kwargs["mode"] = mode
    return gov.record_trial(
        BATCH, hid, sharpe, 252,
        screening_level=level,
        narrative_hash=narrative, policy_hash=policy,
        consume_backtest=False,  # 记账语义不依赖配额扣减（免 start_round）
        **kwargs,
    )


def _resume_ctx(ctx, log):
    """用当前事件流重建 state（模拟恢复时从事实源 fold）。"""
    ctx.state = ExecutionState.from_events(log.events, ctx.run_id)
    return ctx


# ---- 1. 首次记账：落 _effect + scope，N 增一次 -------------------------

def test_first_record_attaches_effect_meta_and_folds(tmp_path):
    gov, log, ctx = _make(tmp_path)
    rec = _record(gov)
    assert rec.trial_index == 1
    assert gov.get_trial_n(BATCH) == 1
    events = log.query(flow_events.TRIAL_RECORDED)
    assert len(events) == 1
    meta = read_effect(events[0].payload)
    assert meta is not None
    assert meta["op"] == TRIAL_OP
    assert meta["kind"] == "STATE_WRITE"
    assert meta["fp"] == meta["effect_key"]
    assert events[0].scope.get("run_id") == "r1"
    # Effect 投影从事件可读回
    _resume_ctx(ctx, log)
    key = compute_trial_effect_key(
        ctx, batch_id=BATCH, hid=HID,
        screening_level=ScreeningLevel.BACKTESTED,
        narrative_hash="n1", policy_hash="p1", mode="production",
    )
    assert ctx.state.lookup(key, key) is not None


# ---- 2. RESUME 命中：读回 TrialRecord，不记账、不增 N -------------------

def test_resume_hit_reads_back_without_recording(tmp_path):
    gov, log, ctx = _make(tmp_path)
    first = _record(gov)
    _resume_ctx(ctx, log)
    trial_ev_before = len(log.query(flow_events.TRIAL_RECORDED))

    second = _record(gov)
    assert second is not None
    assert second.hid == HID
    assert second.net_sharpe == first.net_sharpe
    assert second.trial_index == first.trial_index
    # 负向：N 不变、TRIAL_RECORDED 不重复 append
    assert gov.get_trial_n(BATCH) == 1
    assert len(log.query(flow_events.TRIAL_RECORDED)) == trial_ev_before
    # RESUME 命中留痕（replay_count 由 fold 派生）
    replayed = log.query(flow_events.EFFECT_REPLAYED)
    assert len(replayed) == 1
    _resume_ctx(ctx, log)
    key = compute_trial_effect_key(
        ctx, batch_id=BATCH, hid=HID,
        screening_level=ScreeningLevel.BACKTESTED,
        narrative_hash="n1", policy_hash="p1", mode="production",
    )
    assert ctx.state.effects[key].replay_count == 1


# ---- 3. READ_ONLY 命中：零 append -------------------------------------

def test_readonly_hit_zero_append(tmp_path):
    gov, log, ctx = _make(tmp_path, mode=RESUME)
    _record(gov)                     # 先 RESUME 记账落 Effect
    ctx.mode = READ_ONLY             # 再切只读做命中读回
    _resume_ctx(ctx, log)
    before = len(log.events)
    rec = _record(gov)
    assert rec.hid == HID
    assert len(log.events) == before  # EFFECT_REPLAYED 也不写


# ---- 4. READ_ONLY 未命中：抛停且零 append ------------------------------

def test_readonly_miss_stops_with_zero_append(tmp_path):
    gov, log, ctx = _make(tmp_path, mode=READ_ONLY)
    with pytest.raises(TrialReplayStop):
        _record(gov)
    assert len(log.events) == 0
    assert gov.get_trial_n(BATCH) == 0


# ---- 5. impl_fp 变更换键：不命中，RESUME 重记 --------------------------

def test_impl_fp_change_forces_rerecord(tmp_path):
    gov, log, ctx = _make(tmp_path, impl_fp="trial_record_v1")
    _record(gov)
    ctx.impl_fp = "trial_record_v2"
    _resume_ctx(ctx, log)
    _record(gov)
    # 两条 TRIAL_RECORDED：旧键一条 + 新键一条（不同 Effect）
    assert len(log.query(flow_events.TRIAL_RECORDED)) == 2


# ---- 6. 跨 run 隔离：别的 run 不命中 -----------------------------------

def test_cross_run_no_hit(tmp_path):
    gov, log, ctx = _make(tmp_path, run_id="r1")
    _record(gov)
    other = TrialReplayContext(
        run_id="r2", state=ExecutionState(run_id="r2"),
        event_log=log, mode=RESUME,
    )
    gov.replay_context = other
    # r2 的 state 投影为空 → 未命中 → 正常记账
    _record(gov)
    assert len(log.query(flow_events.TRIAL_RECORDED)) == 2


# ---- 7. mode 进键：exploratory 与 production 不互命中 ------------------

def test_mode_change_forces_rerecord(tmp_path):
    gov, log, ctx = _make(tmp_path)
    _record(gov, mode="production")
    _resume_ctx(ctx, log)
    _record(gov, mode="exploratory")
    assert len(log.query(flow_events.TRIAL_RECORDED)) == 2


# ---- 8. 同 hid 不同阶段：不同 Effect（保护 TrialCounter N 语义） ------

def test_same_hid_different_level_are_distinct_effects(tmp_path):
    gov, log, ctx = _make(tmp_path)
    _record(gov, level=ScreeningLevel.PROXY_SCREENED)
    _resume_ctx(ctx, log)
    _record(gov, level=ScreeningLevel.BACKTESTED)
    # N 语义保留：同 hid 只计一次（counted_hids 去重），但两条记录合法
    assert gov.get_trial_n(BATCH) == 1
    assert len(log.query(flow_events.TRIAL_RECORDED)) == 2


# ---- 9. 负向对照：无 context 时行为不变（重复记账仍增 N） --------------

def test_no_context_keeps_legacy_behavior(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.db"))
    gov = GovernanceLayer(KernelConfig(), event_log=log)
    assert gov.replay_context is None
    _record(gov)
    _record(gov)
    assert len(log.query(flow_events.TRIAL_RECORDED)) == 2
    # 无 context → 无 _effect 元数据（默认零行为变更）
    assert all(
        read_effect(e.payload) is None
        for e in log.query(flow_events.TRIAL_RECORDED)
    )


# ---- 10. 键碰撞负向：任一身份参数变化都换键 ----------------------------

def test_effect_key_distinguishes_all_identity_params(tmp_path):
    gov, log, ctx = _make(tmp_path)
    base = dict(
        batch_id=BATCH, hid=HID,
        screening_level=ScreeningLevel.BACKTESTED,
        narrative_hash="n1", policy_hash="p1", mode="production",
    )
    key = compute_trial_effect_key(ctx, **base)
    for field, value in (
        ("batch_id", "b_other"), ("hid", "h_other"),
        ("screening_level", ScreeningLevel.L2_ENCODED),
        ("narrative_hash", "n2"), ("policy_hash", "p2"),
        ("mode", "exploratory"),
    ):
        changed = dict(base)
        changed[field] = value
        assert compute_trial_effect_key(ctx, **changed) != key, field


# ---- 11. 原子性：命中事件 payload 重建 TrialRecord（不靠第二真相源） --

def test_effect_meta_is_attached_in_same_trial_event(tmp_path):
    gov, log, ctx = _make(tmp_path)
    _record(gov)
    event = log.query(flow_events.TRIAL_RECORDED)[0]
    meta = read_effect(event.payload)
    assert meta["effect_key"]
    # 去掉保留键后 payload 可直接重建 TrialRecord（同一次 append）
    payload = {
        k: v for k, v in event.payload.items()
        if k not in ("_effect", "_scope")
    }
    from quant_swarm.core.stats.trial_counter import TrialRecord
    rec = TrialRecord(**payload)
    assert rec.hid == HID
    assert rec.counted_in_n is True
    # effect_key 与 TrialEffectMeta 契约一致
    assert TrialEffectMeta(
        run_id="r1", effect_key=meta["effect_key"]
    ).fp == meta["fp"]
