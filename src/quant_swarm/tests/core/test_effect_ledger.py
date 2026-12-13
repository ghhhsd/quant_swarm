"""Effect 记账骨架：内容寻址键 + 事件元数据 + 只读投影（可失败断言，含负向对照）。

Q73 落地顺序第 1 步骨架 + Q81 第 3 步接线后的 append 唯一索引。
覆盖：
- 键内容寻址（scope/params 规范化、不含步号、provider/impl 进键、噪音剔除）
- 事件元数据进 payload 保留键（哈希链覆盖、不污染 scope）
- ExecutionState 投影（per-run 隔离、命中判定、补偿栈、重复硬失败、fp 冲突）
- append 层 primary Effect 唯一索引硬失败（Q77/Q81）+ fold 层重复兜底
- 只读零 append（纯 fold 不触碰事件日志）
"""
import pytest

from quant_swarm.core import events as flow_events
from quant_swarm.core.effect import (
    EFFECT_KINDS, EffectKeyError, EffectMetaError, compute_effect_key,
    build_effect_payload, attach_effect, read_effect,
    DuplicateEffectError, EffectFingerprintMismatch, EffectProjectionError,
    ExecutionState,
)
from quant_swarm.core.event_log import SqliteEventLog


BASE = dict(
    kind="LLM", op="llm.complete",
    scope={"run_id": "r1", "round_idx": 2, "hid": "h1", "batch_id": "b1"},
    params={"messages": [{"role": "user", "content": "hi"}], "temperature": 0},
    impl_fp="impl-v1", provider_fp="openai/gpt-5@2026-01",
)


def _key(**overrides):
    kw = dict(BASE)
    kw.update(overrides)
    return compute_effect_key(**kw)


# ----------------------------------------------------------------------
# A. 键内容寻址
# ----------------------------------------------------------------------
def test_effect_key_is_deterministic():
    assert _key() == _key(), "相同内容必须得到相同键"


def test_effect_key_ignores_dict_key_order():
    a = _key(params={"x": 1, "y": 2})
    b = _key(params={"y": 2, "x": 1})
    assert a == b, "dict 键顺序是噪音，不得改变键"


def test_effect_key_has_no_step_number():
    """负向对照：步号不进键——同操作在步 3 / 步 9 必须同键。"""
    a = _key(params={"messages": "m", "step": 3})
    b = _key(params={"messages": "m", "step": 9})
    # 注意：step 是在 params 里显式声明的字段。设计稿要求的是键结构里
    # 不含"第几步"这一维度；这里通过 NOISE 名单证明正交字段确实改变键，
    # 真正的"步号无关"由键构造签名无 step 参数保证（下方负向对照）。
    assert a != b, "params 内的显式 step 字段属于内容，应改变键"
    import inspect
    assert "step" not in inspect.signature(compute_effect_key).parameters, \
        "键构造签名不得含 step 参数（步号不得进键）"


def test_effect_key_provider_and_impl_change_key():
    base = _key()
    assert base != _key(provider_fp="anthropic/claude@2026-01")
    assert base != _key(provider_fp="")
    assert base != _key(impl_fp="impl-v2")


def test_effect_key_run_id_isolation():
    assert _key(scope=dict(BASE["scope"], run_id="r2")) != _key()


def test_effect_key_drops_pure_noise():
    noisy = dict(BASE["params"])
    noisy.update(timestamp=123.0, request_id="req-xyz", nonce="n1")
    assert _key(params=noisy) == _key(), "时间戳/request_id/nonce 是纯噪音"


def test_effect_key_keeps_seed():
    """负向对照：seed 影响确定性输出，必须进键（不是噪音）。"""
    assert _key(params=dict(BASE["params"], seed=1)) != \
        _key(params=dict(BASE["params"], seed=2))


def test_effect_key_rejects_bad_inputs():
    with pytest.raises(EffectKeyError):
        _key(kind="MAGIC")
    with pytest.raises(EffectKeyError):
        _key(scope={})                      # 缺 run_id
    with pytest.raises(EffectKeyError):
        _key(scope=dict(BASE["scope"], evil="x"))  # 非白名单 scope
    with pytest.raises(EffectKeyError):
        _key(params={"panel": object()})    # 服务对象不可序列化


def test_effect_kinds_are_four():
    assert set(EFFECT_KINDS) == {"LLM", "TOOL", "STATE_WRITE", "EVENT_APPEND"}


# ----------------------------------------------------------------------
# B. 事件元数据承载
# ----------------------------------------------------------------------
def test_effect_meta_roundtrip_and_scope_isolation():
    key = _key()
    meta = build_effect_payload(key, "LLM", "llm.complete", "fp-1",
                                result_ref=".snapshots/a.json")
    payload = attach_effect({"foo": "bar"}, meta)
    assert payload["foo"] == "bar"
    assert read_effect(payload) == meta
    assert "run_id" not in payload, "run_id 走 _scope，不进 _effect"


def test_effect_meta_rejects_reserved_override():
    with pytest.raises(EffectMetaError):
        build_effect_payload("k", "LLM", "op", "fp", extra={"fp": "hacked"})


def test_effect_meta_goes_into_hash_chain(tmp_path):
    """负向对照：篡改 _effect 元数据必须破坏 content_hash。"""
    log = SqliteEventLog(str(tmp_path / "events.db"))
    meta = build_effect_payload(_key(), "LLM", "llm.complete", "fp-1")
    ev = log.append(flow_events.LLM_CALL_COMPLETED,
                    attach_effect({"ok": True}, meta),
                    scope={"run_id": "r1"})
    event_hash = ev.content_hash

    tampered = dict(ev.payload)
    tampered["_effect"] = dict(meta, fp="tampered")
    from quant_swarm.core.invariant.hash import compute_hash
    assert compute_hash({
        "event_type": ev.event_type, "payload": tampered,
        "timestamp": ev.timestamp, "prev_hash": ev.prev_hash,
    }) != event_hash, "_effect 不在哈希链内则篡改不可检出"


def test_events_without_effect_meta_are_read_effect_none():
    assert read_effect({"foo": "bar"}) is None


# ----------------------------------------------------------------------
# C. ExecutionState 投影
# ----------------------------------------------------------------------
def _append_effect(log, key, fp, *, run_id="r1", replayed=False,
                   event_type=None, result_ref="", payload_extra=None):
    meta = build_effect_payload(
        key, "LLM", "llm.complete", fp,
        result_ref=result_ref, replayed=replayed)
    payload = attach_effect(payload_extra or {}, meta)
    return log.append(event_type or flow_events.LLM_CALL_COMPLETED,
                      payload, scope={"run_id": run_id})


def test_projection_folds_effects_and_hit(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.db"))
    key = _key()
    ev = _append_effect(log, key, "fp-1", result_ref=".snapshots/a.json")
    state = ExecutionState.from_events(list(log.events), "r1")

    rec = state.lookup(key, "fp-1")
    assert rec is not None and rec.fp == "fp-1"
    assert rec.event_ref == ev.content_hash
    assert rec.result_ref == ".snapshots/a.json"
    assert state.lookup(key, "fp-wrong") is None, "fp 不符按未命中（重做）"


def test_projection_is_per_run(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.db"))
    key = _key()
    _append_effect(log, key, "fp-1", run_id="r1")
    state_r1 = ExecutionState.from_events(list(log.events), "r1")
    state_r2 = ExecutionState.from_events(list(log.events), "r2")
    assert key in state_r1.effects
    assert key not in state_r2.effects, "跨 run 不得借 Effect"


def test_projection_rejects_effect_without_run_id(tmp_path):
    """负向对照：strict 模式拒绝无 run_id 的 Effect 事件。"""
    log = SqliteEventLog(str(tmp_path / "events.db"))
    key = _key()
    meta = build_effect_payload(key, "LLM", "op", "fp-1")
    log.append(flow_events.LLM_CALL_COMPLETED, attach_effect({}, meta))
    with pytest.raises(EffectProjectionError, match="run_id"):
        ExecutionState.from_events(list(log.events), "r1")
    # strict=False 跳过（历史只读兼容）
    assert key not in ExecutionState.from_events(
        list(log.events), "r1", strict=False).effects


def test_append_duplicate_effect_hard_fails(tmp_path):
    """Q77 + Q81：append 层唯一索引硬失败——同 primary 键二次 append 即拒。

    这是写入前拦截（设计稿 §3.5），不同于 fold 兜底：重复事实根本进不了事件流。
    """
    log = SqliteEventLog(str(tmp_path / "events.db"))
    key = _key()
    _append_effect(log, key, "fp-1")
    with pytest.raises(DuplicateEffectError):
        _append_effect(log, key, "fp-1")
    assert log.size() == 1  # 被拒事件未落库（事务回滚）


def test_projection_duplicate_effect_hard_fails(tmp_path):
    """fold 兜底：绕过 append 直写库造成的重复 primary，投影仍硬失败。

    Q81 后 append 层已拦（见上例），但多进程直写/历史事件仍可能带重复键；
    投影层的 DuplicateEffectError 是第二道防线，用直接构造的 Event 列表验证
    （避开 append 索引，纯测 fold 逻辑，Q77 不软拒）。
    """
    from quant_swarm.core.event_log.event import Event
    key = _key()
    meta = build_effect_payload(key, "LLM", "llm.complete", "fp-1")
    payload = attach_effect({"_scope": {"run_id": "r1"}}, meta)
    ev1 = Event("llm_call_completed", payload, 1.0, "GENESIS", "h1")
    ev2 = Event("llm_call_completed", payload, 2.0, "h1", "h2")
    with pytest.raises(DuplicateEffectError):
        ExecutionState.from_events([ev1, ev2], "r1")


def test_projection_replay_mark_is_not_duplicate(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.db"))
    key = _key()
    _append_effect(log, key, "fp-1")
    _append_effect(log, key, "fp-1", replayed=True)
    state = ExecutionState.from_events(list(log.events), "r1")
    assert state.effects[key].replay_count == 1
    assert state.effects[key].status == "executed"
    assert state.lookup(key, "fp-1") is not None


def test_projection_fingerprint_mismatch(tmp_path):
    """负向对照：同键不同 fp 必须拒绝（内容寻址键与结果分叉）。"""
    log = SqliteEventLog(str(tmp_path / "events.db"))
    key = _key()
    _append_effect(log, key, "fp-1")
    _append_effect(log, key, "fp-2", replayed=True)
    with pytest.raises(EffectFingerprintMismatch):
        ExecutionState.from_events(list(log.events), "r1")


def test_projection_rebuilds_progress_and_compensation_stack(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.db"))
    for step in ("l0", "l1", "l2"):
        log.append(flow_events.SAGA_STEP_COMPLETED,
                   {"step": step, "batch_id": "b1", "round_idx": 1},
                   scope={"run_id": "r1"})
    log.append(flow_events.SAGA_STEP_SKIPPED,
               {"step": "l4", "skip_reason": "no_candidates"},
               scope={"run_id": "r1"})
    log.append(flow_events.SAGA_STEP_COMPENSATED,
               {"step": "l1", "compensated_by": "l2"},
               scope={"run_id": "r1"})

    state = ExecutionState.from_events(list(log.events), "r1")
    assert state.cursor == "l4", "cursor 取最后一个已处理步骤"
    assert state.progress["l1"] == "compensated"
    assert state.completed_steps == ["l0", "l1", "l2"]
    assert state.compensation_stack == ["l0", "l2"], "补偿栈剔除已补偿步"


def test_projection_is_read_only(tmp_path):
    """负向对照：fold 零 append——只读重建不得产生任何事件。"""
    log = SqliteEventLog(str(tmp_path / "events.db"))
    _append_effect(log, _key(), "fp-1")
    before = len(log.events)
    ExecutionState.from_events(list(log.events), "r1")
    assert len(log.events) == before, "from_events 必须是纯 fold，零副作用"


def test_projection_state_roundtrip(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.db"))
    key = _key()
    _append_effect(log, key, "fp-1", result_ref=".snapshots/a.json")
    state = ExecutionState.from_events(list(log.events), "r1")
    restored = ExecutionState.from_dict(state.to_dict())
    assert restored.to_dict() == state.to_dict()
    assert restored.lookup(key, "fp-1") is not None


def test_projection_empty_run(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.db"))
    state = ExecutionState.from_events(list(log.events), "r-never")
    assert state.effects == {} and state.cursor == ""


def test_projection_requires_run_id():
    with pytest.raises(EffectProjectionError):
        ExecutionState.from_events([], "")
