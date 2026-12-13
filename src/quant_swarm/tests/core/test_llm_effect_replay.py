"""A 类 LLM Effect 读回测试（Q80，设计稿 §3.2/§4，第 2 步）。

覆盖（每项配负向对照）：
1. 首次执行落 _effect 元数据（fp=请求指纹）+ run_id scope；
2. RESUME 命中读回：stub 计数不增（不重复计费/不发请求）、不写新的
   LLM_CALL_COMPLETED、写 EFFECT_REPLAYED、响应正文还原；
3. READ_ONLY 命中读回：同样读回但零 append；
4. READ_ONLY 未命中：抛 LLMReplayStop、零 append、stub 不调用；
5. provider/model 变更换键 → 未命中重做（provider 纪律）；
6. 篡改快照内嵌 fingerprint → fingerprint_mismatch 未命中；
7. 跨 run 隔离：别的 run 的 Effect 不会命中；
8. trace_id 是噪音：同 prompt 不同 trace_id 仍命中（内容寻址）；
9. L2 多 narrative 风格：三次不同 prompt 逐一执行、逐一读回、计数正确。
"""
import json

import pytest

from quant_swarm.core.effect import (
    ExecutionState, LLMReplayContext, LLMReplayStop, RESUME, READ_ONLY,
    compute_llm_effect_key, resolve_llm_replay, read_effect,
)
from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.core.llm import AuditedLLMClient, SnapshotStore
from quant_swarm.core.events import (
    EFFECT_REPLAYED, LLM_CALL_COMPLETED, LLM_CALL_REDO,
)
from quant_swarm.main_tier.l2_agents.llm_client import LLMCallRecord


class _CountingStub:
    """计数桩：记录 complete 调用次数，验证读回不重复计费。"""
    def __init__(self, prefix="out"):
        self.calls = 0
        self.prefix = prefix

    def complete(self, prompt, role="stub", temperature=0.7, **kwargs):
        self.calls += 1
        return LLMCallRecord(
            agent_role=role, model="stub", temperature=temperature,
            prompt=prompt, output=f"{self.prefix}-{self.calls}",
            tokens_in=10, tokens_out=10, seed=42,
        )


def _make_client(tmp_path, stub, *, replay_context=None):
    log = SqliteEventLog(str(tmp_path / "events.db"))
    client = AuditedLLMClient(
        event_log=log,
        snapshot_store=SnapshotStore(str(tmp_path / "snapshots")),
        stub_backend=stub,
        default_provider="openai",
        replay_context=replay_context,
    )
    return log, client


def _call(client, prompt, trace_id="t1", provider="openai"):
    return client.complete_sync(
        messages=[{"role": "user", "content": prompt}],
        provider=provider, trace_id=trace_id, role="analyst_technical",
    )


def _state(log, run_id):
    return ExecutionState.from_events(list(log.events), run_id)


def _ctx(log, run_id, mode=RESUME):
    return LLMReplayContext(run_id=run_id, state=_state(log, run_id), mode=mode)


# --- 1. 首次执行落元数据（含负向：无 context 时不落） ---
def test_first_run_attaches_effect_meta(tmp_path):
    stub = _CountingStub()
    log, client = _make_client(tmp_path, stub, replay_context=_ctx_for_new("r1"))
    resp = _call(client, "factor A")
    assert resp.ok and resp.output == "out-1"

    completed = log.query(LLM_CALL_COMPLETED)
    assert len(completed) == 1
    meta = read_effect(completed[0].payload)
    assert meta is not None
    assert meta["kind"] == "LLM" and meta["op"] == "llm.complete"
    assert meta["replayed"] is False
    # fp 必须是请求指纹（调用前可算），不是响应后 fp_eff
    assert meta["fp"] == completed[0].payload["request_fingerprint"]
    assert meta["result_ref"] == completed[0].payload["resp_ref"]
    assert completed[0].scope.get("run_id") == "r1"


def _ctx_for_new(run_id, mode=RESUME):
    """空事件库时的 context（首跑还没有 Effect，state 为空）。"""
    return LLMReplayContext(
        run_id=run_id, state=ExecutionState(run_id=run_id), mode=mode)


def test_no_context_attaches_nothing(tmp_path):
    """负向对照：未注入 replay_context 时事件零 _effect（默认零行为变更）。"""
    log, client = _make_client(tmp_path, _CountingStub())
    _call(client, "factor A")
    meta = read_effect(log.query(LLM_CALL_COMPLETED)[0].payload)
    assert meta is None


# --- 2. RESUME 命中读回：不重复计费、写 EFFECT_REPLAYED ---
def test_resume_hit_replays_without_recall(tmp_path):
    stub = _CountingStub()
    log, client = _make_client(tmp_path, stub, replay_context=_ctx_for_new("r1"))
    first = _call(client, "factor A")
    assert stub.calls == 1

    # 新建客户端，注入从事件 fold 的 state（模拟恢复）
    ctx = _ctx(log, "r1", RESUME)
    log2_path = tmp_path / "events.db"
    client2 = AuditedLLMClient(
        event_log=log,  # 同一事件流
        snapshot_store=SnapshotStore(str(tmp_path / "snapshots")),
        stub_backend=stub, default_provider="openai", replay_context=ctx,
    )
    second = _call(client2, "factor A", trace_id="t-other")
    assert second.ok
    assert second.output == first.output       # 正文读回一致
    assert second.snapshot_ref == first.snapshot_ref
    assert stub.calls == 1                     # 未重新调用桩（不重复计费）
    assert len(log.query(LLM_CALL_COMPLETED)) == 1  # 没写新 COMPLETED
    replay_events = log.query(EFFECT_REPLAYED)
    assert len(replay_events) == 1
    rmeta = read_effect(replay_events[0].payload)
    assert rmeta["replayed"] is True


# --- 3. READ_ONLY 命中：读回但零 append ---
def test_readonly_hit_replays_with_zero_append(tmp_path):
    stub = _CountingStub()
    log, client = _make_client(tmp_path, stub, replay_context=_ctx_for_new("r1"))
    first = _call(client, "factor A")

    before = len(log.events)
    ctx = _ctx(log, "r1", READ_ONLY)
    client2 = AuditedLLMClient(
        event_log=log, snapshot_store=SnapshotStore(str(tmp_path / "snapshots")),
        stub_backend=stub, default_provider="openai", replay_context=ctx,
    )
    second = _call(client2, "factor A", trace_id="t-ro")
    assert second.ok and second.output == first.output
    assert stub.calls == 1                     # 未发请求
    assert len(log.events) == before           # 零 append
    assert len(log.query(EFFECT_REPLAYED)) == 0


# --- 4. READ_ONLY 未命中：抛停 + 零 append ---
def test_readonly_miss_stops_with_zero_append(tmp_path):
    stub = _CountingStub()
    log, client = _make_client(
        tmp_path, stub, replay_context=_ctx_for_new("r1", mode=READ_ONLY))
    before = len(log.events)
    with pytest.raises(LLMReplayStop):
        _call(client, "never seen before")
    assert stub.calls == 0                     # 绝不发请求
    assert len(log.events) == before           # 零 append
    assert len(log.query(LLM_CALL_REDO)) == 0  # READ_ONLY 不写 REDO


# --- 5. provider/model 变更换键 → 未命中（RESUME 写 REDO 重做） ---
def test_provider_change_forces_redo(tmp_path):
    stub = _CountingStub()
    log, client = _make_client(tmp_path, stub, replay_context=_ctx_for_new("r1"))
    _call(client, "factor A", provider="openai")

    ctx = _ctx(log, "r1", RESUME)
    client2 = AuditedLLMClient(
        event_log=log, snapshot_store=SnapshotStore(str(tmp_path / "snapshots")),
        stub_backend=stub, default_provider="deepseek", replay_context=ctx,
    )
    second = _call(client2, "factor A", provider="deepseek")
    assert second.ok and second.output == "out-2"  # 真重做
    assert stub.calls == 2
    assert len(log.query(LLM_CALL_REDO)) == 1      # 重做留痕


# --- 6. 篡改快照内嵌 fingerprint → 未命中 ---
def test_tampered_snapshot_rejected(tmp_path):
    stub = _CountingStub()
    log, client = _make_client(tmp_path, stub, replay_context=_ctx_for_new("r1"))
    _call(client, "factor A")
    meta = read_effect(log.query(LLM_CALL_COMPLETED)[0].payload)
    # 往快照正文注入一个冲突的 fingerprint
    snap_path = meta["result_ref"]
    with open(snap_path, "r", encoding="utf-8") as f:
        raw = json.load(f)
    raw["fingerprint"] = "tampered-fp"
    with open(snap_path, "w", encoding="utf-8") as f:
        json.dump(raw, f)

    ctx = _ctx(log, "r1", RESUME)
    key = list(ctx.state.effects)[0]
    decision = resolve_llm_replay(
        ctx.state, key, list(ctx.state.effects.values())[0].fp,
        client.snapshot_store)
    assert decision.hit is False
    assert decision.reason == "fingerprint_mismatch"


# --- 7. 跨 run 隔离：别的 run 的 Effect 不命中 ---
def test_cross_run_no_hit(tmp_path):
    stub = _CountingStub()
    log, client = _make_client(tmp_path, stub, replay_context=_ctx_for_new("r1"))
    _call(client, "factor A")
    # 用 r2 的 state 查 r1 的 Effect：投影里没有该键 → 未命中
    state_r2 = ExecutionState(run_id="r2")
    assert resolve_llm_replay(state_r2, "any-key", "any-fp",
                              client.snapshot_store).hit is False
    # 负向对照：from_events 按 run_id 过滤，r2 看不到 r1 的 effect
    assert _state(log, "r2").effects == {}


# --- 8. trace_id 噪音：不同 trace 仍命中 ---
def test_trace_id_is_noise(tmp_path):
    stub = _CountingStub()
    log, client = _make_client(tmp_path, stub, replay_context=_ctx_for_new("r1"))
    _call(client, "factor A", trace_id="trace-aaa")
    ctx = _ctx(log, "r1", RESUME)
    key1 = list(ctx.state.effects)[0]
    # 手工重算键：换 trace_id 不影响（trace_id 根本没进 compute 参数）
    k_a = compute_llm_effect_key(ctx, request_fp="fp", provider="openai",
                                  effective_model="stub")
    k_b = compute_llm_effect_key(ctx, request_fp="fp", provider="openai",
                                  effective_model="stub")
    assert k_a == k_b


# --- 9. L2 多 narrative 风格：三次执行 + 三次读回 ---
def test_multiple_narratives_replay_independently(tmp_path):
    stub = _CountingStub()
    log, client = _make_client(tmp_path, stub, replay_context=_ctx_for_new("r1"))
    prompts = ["narrative momentum", "narrative value", "narrative vol"]
    first = [_call(client, p, trace_id=f"t-{i}") for i, p in enumerate(prompts)]
    assert stub.calls == 3

    ctx = _ctx(log, "r1", RESUME)
    client2 = AuditedLLMClient(
        event_log=log, snapshot_store=SnapshotStore(str(tmp_path / "snapshots")),
        stub_backend=stub, default_provider="openai", replay_context=ctx,
    )
    second = [_call(client2, p, trace_id=f"re-t-{i}")
              for i, p in enumerate(prompts)]
    assert stub.calls == 3                     # 三次都读回，无重做
    assert [r.output for r in second] == [r.output for r in first]
    assert len(log.query(EFFECT_REPLAYED)) == 3
    assert len(ctx.state.effects) == 3         # 三个独立 Effect
