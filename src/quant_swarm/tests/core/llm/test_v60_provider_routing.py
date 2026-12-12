"""v6.0 provider 血统治理：七条可失败 P0 断言（含负向对照）。

覆盖：
1. provider 进指纹（同 prompt/参数仅换 provider → 指纹必不同）
2. fallback 不留暗账（熔断失败写拒绝事件，不切 provider、不产可用产物）
3. 裁判锁死（不可变角色无 provider，切换审批也拒绝）
4. 路由确定性（同快照重放，每跳 provider/版本逐位一致）
5. 版本快照（服务端实际版本变化 → effective 指纹变化 + model_config_changed）
6. 评分分段（跨模型配置段比较被拒，段内比较允许）
7. 降级隔离（degraded 产物即便过 schema 也不得计入 N / promotion）
"""
import asyncio
import time

import pytest

from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.core.events import (
    DEGRADED_PRODUCT_QUARANTINED,
    MODEL_CONFIG_CHANGED,
    PROVIDER_FALLBACK_REJECTED,
    PROVIDER_ROUTING_VIOLATION,
    PROVIDER_SWITCHED,
)
from quant_swarm.core.llm import (
    AuditedLLMClient,
    CrossSegmentComparisonError,
    DegradedProductError,
    ImplicitFallbackError,
    ModelConfigRegistry,
    NonLLMRoleError,
    RequestFingerprint,
    RoutingViolationError,
    ScorePoint,
    assert_countable_in_n,
    assert_no_implicit_fallback,
    assert_promotable,
    assert_route_honored,
    assert_same_segment,
    assert_series_same_segment,
    audit_provider_switch,
    config_key,
    create_llm_client,
    mark_degraded,
    quarantine,
    reject_fallback,
    resolve_provider,
    routing_table_hash,
    segment_scores,
    validate_routing_table,
)
from quant_swarm.main_tier.l2_agents.llm_client import StubLLMClient


def _log(tmp_path, name="provider.jsonl"):
    return SqliteEventLog(str(tmp_path / name))


def _client(tmp_path, *, enforce=True, log=None, **kwargs):
    return create_llm_client(
        event_log=log or _log(tmp_path),
        snapshot_store=None,
        enforce_role_routing=enforce,
        stub_backend=StubLLMClient("stub", seed=7),
        **kwargs,
    )


# ----------------------------------------------------------------------
# P0-1：provider 进指纹
# ----------------------------------------------------------------------
def test_provider_changes_fingerprint():
    kwargs = dict(
        messages=[{"role": "user", "content": "同一句 prompt"}],
        params={"temperature": 0.0, "max_tokens": 128},
        schema={"type": "object"},
    )
    a = RequestFingerprint.compute("openai", "pinned-v1", **kwargs)
    b = RequestFingerprint.compute("deepseek", "pinned-v1", **kwargs)
    assert a.combined_hash != b.combined_hash, (
        "仅换 provider 不得命中旧缓存 / 旧幂等结果")


def test_provider_switched_but_same_prompt_fingerprint_differs_from_served():
    fp = RequestFingerprint.compute(
        "openai", "pinned-v1",
        [{"role": "user", "content": "x"}], {"temperature": 0.0})
    eff = fp.for_served_model("served-2026-11")
    assert eff.combined_hash != fp.combined_hash
    assert eff.provider == "openai"
    assert eff.served_model == "served-2026-11"


# ----------------------------------------------------------------------
# P0-2：fallback 不留暗账
# ----------------------------------------------------------------------
def test_circuit_failure_rejects_fallback_and_produces_no_result(tmp_path):
    log = _log(tmp_path)
    # 不走桩后端：桩路径不发起真实请求，自然也不经过熔断。
    client = AuditedLLMClient(
        event_log=log, snapshot_store=None,
        enforce_role_routing=True, default_provider="deepseek")

    async def fake_chat(payload, http_client):
        return {"choices": [{"message": {"content": "{}"}}],
                "usage": {}, "model": "deepseek-chat"}
    client._adapters["deepseek"].chat = fake_chat
    client._get_http = lambda: None

    decision = resolve_provider("narrator")
    provider = decision.provider

    # 制造熔断打开；不切 provider，候选挂起。
    client.circuit_breaker._state[provider] = {
        "failures": 99, "open": True, "opened_at": time.time()}

    resp = client.complete_sync(
        messages=[{"role": "user", "content": "x"}],
        role="narrator", trace_id="t-fallback")

    assert resp.ok is False
    events = [e.event_type for e in log.events]
    assert PROVIDER_FALLBACK_REJECTED in events
    assert PROVIDER_SWITCHED not in events
    assert "llm_call_completed" not in events
    reject = [e for e in log.events
              if e.event_type == PROVIDER_FALLBACK_REJECTED][0]
    assert reject.payload["decision"] == "suspend_candidate_no_switch"
    assert reject.payload["provider"] == provider


def test_explicit_provider_override_is_rejected(tmp_path):
    """负向对照：Agent 试图临场改 provider → 写违规事件并拒绝。"""
    log = _log(tmp_path)
    client = _client(tmp_path, log=log)
    resp = asyncio.run(client.complete(
        messages=[{"role": "user", "content": "x"}],
        provider="qwen", role="narrator", trace_id="t-override"))
    assert resp.ok is False
    assert any(e.event_type == PROVIDER_ROUTING_VIOLATION
               for e in log.events)
    with pytest.raises(RoutingViolationError):
        assert_route_honored(
            resolve_provider("narrator"), "qwen")


# ----------------------------------------------------------------------
# P0-3：裁判锁死
# ----------------------------------------------------------------------
def test_referee_has_no_provider_and_cannot_switch(tmp_path):
    log = _log(tmp_path)
    for role in ("validator", "risk_guard", "position_reviewer"):
        with pytest.raises(NonLLMRoleError):
            resolve_provider(role)

    client = _client(tmp_path, log=log)
    with pytest.raises(NonLLMRoleError):
        client.complete_sync(
            messages=[{"role": "user", "content": "x"}],
            role="validator", trace_id="t-referee")

    with pytest.raises(NonLLMRoleError):
        audit_provider_switch(
            log, provider_from="deepseek", provider_to="qwen",
            reason="人工审批", approval_ref="APR-1", role="validator")
    assert not [e for e in log.events if e.event_type == PROVIDER_SWITCHED]


def test_implicit_switch_without_approval_is_rejected(tmp_path):
    log = _log(tmp_path)
    with pytest.raises(ImplicitFallbackError):
        audit_provider_switch(
            log, provider_from="deepseek", provider_to="qwen",
            reason="", approval_ref="", role="narrator")


def test_approved_switch_is_audited_and_marked_degraded(tmp_path):
    log = _log(tmp_path)
    payload = audit_provider_switch(
        log, provider_from="deepseek", provider_to="openai",
        reason="人工冻结表变更", approval_ref="APR-2026-11", role="debate_bear")
    assert payload["degraded"] is True
    event = [e for e in log.events if e.event_type == PROVIDER_SWITCHED][0]
    assert event.payload["approval_ref"] == "APR-2026-11"
    assert event.payload["degraded"] is True


# ----------------------------------------------------------------------
# P0-4：路由确定性（同任务快照重放逐位一致）
# ----------------------------------------------------------------------
def test_route_snapshot_replay_is_bit_identical(tmp_event_log, tmp_path):
    roles = ("narrator", "analyst_technical", "debate_bull",
             "debate_bear", "codegen")
    table_hash = routing_table_hash()
    validate_routing_table(available_providers=set(
        create_llm_client(event_log=tmp_event_log).providers))

    snapshots = []
    for run in range(2):
        log = _log(tmp_path, f"route-{run}.jsonl")
        client = _client(tmp_path, log=log)
        for role in roles:
            client.complete_sync(
                messages=[{"role": "user", "content": f"replay-{role}"}],
                role=role, trace_id=f"t-{run}-{role}")
        routes = [
            e.payload["routing"]
            for e in log.events
            if e.event_type == "llm_call_completed"
            and e.payload.get("routing")
        ]
        snapshots.append(routes)

    assert snapshots[0] == snapshots[1]
    assert all(r["table_hash"] == table_hash for r in snapshots[0])
    assert {r["role"]: r["provider"] for r in snapshots[0]}["debate_bear"] \
        != {r["role"]: r["provider"] for r in snapshots[0]}["debate_bull"]


# ----------------------------------------------------------------------
# P0-5：版本快照（服务端静默升级）
# ----------------------------------------------------------------------
def test_served_model_change_updates_fingerprint_and_writes_event(tmp_path):
    from quant_swarm.core.llm.config import PROVIDERS

    log = _log(tmp_path)
    client = AuditedLLMClient(
        event_log=log, snapshot_store=None,
        enforce_role_routing=True,
        default_provider="deepseek",
    )
    served = {"version": "model-v1"}

    async def fake_chat(payload, http_client):
        return {
            "choices": [{"message": {"content": "{}"}}],
            "usage": {}, "model": served["version"],
        }
    client._adapters["deepseek"].chat = fake_chat
    client._get_http = lambda: None

    def call(text):
        return asyncio.run(client.complete(
            messages=[{"role": "user", "content": text}],
            provider="deepseek", role="narrator",
            trace_id=f"t-{text}", temperature=0.7))

    first = call("one")
    served["version"] = "model-v2"     # 厂商同 API 名静默升级
    second = call("two")

    assert first.served_model == "model-v1"
    assert second.served_model == "model-v2"
    assert first.fingerprint != second.fingerprint

    changes = [e for e in log.events
               if e.event_type == MODEL_CONFIG_CHANGED]
    assert len(changes) == 1
    assert changes[0].payload["previous_served_model"] == "model-v1"
    assert changes[0].payload["served_model"] == "model-v2"
    assert changes[0].payload["segment"] == 2
    assert "seg2" in changes[0].payload["eval_anchor"]


# ----------------------------------------------------------------------
# P0-6：评分分段
# ----------------------------------------------------------------------
def test_cross_segment_score_comparison_is_rejected():
    old = ScorePoint(seq=1, config_key=config_key("deepseek", "v1"),
                     score=0.8)
    new = ScorePoint(seq=2, config_key=config_key("deepseek", "v2"),
                     score=0.4)
    with pytest.raises(CrossSegmentComparisonError):
        assert_same_segment(old, new)
    with pytest.raises(CrossSegmentComparisonError):
        assert_series_same_segment([old, new])

    segments = segment_scores([old, new])
    assert len(segments) == 2
    same_seg = ScorePoint(seq=3, config_key=old.config_key, score=0.7)
    assert_same_segment(old, same_seg)   # 负向对照：段内允许
    assert_series_same_segment([old, same_seg])


def test_registry_derives_stable_anchor_before_any_change():
    reg = ModelConfigRegistry()
    anchor = reg.eval_anchor("deepseek", "pinned")
    assert anchor == reg.eval_anchor("deepseek", "pinned")
    assert reg.segment("deepseek", "pinned") == 1


# ----------------------------------------------------------------------
# P0-7：降级隔离
# ----------------------------------------------------------------------
def test_degraded_product_cannot_count_in_n_or_promote(tmp_path):
    log = _log(tmp_path)
    candidate = {"hid": "h1", "schema_valid": True, "metrics": {"sharpe": 9}}
    degraded = mark_degraded(candidate, reason="provider fallback 产物")

    # 负向对照：原件正常，降级件即使 schema 全过也不放行。
    assert_promotable(candidate)
    with pytest.raises(DegradedProductError):
        assert_promotable(degraded)
    with pytest.raises(DegradedProductError):
        assert_countable_in_n(degraded)

    quarantine(log, item_id="h1", reason="provider fallback 产物")
    assert any(e.event_type == DEGRADED_PRODUCT_QUARANTINED
               for e in log.events)
    assert_no_implicit_fallback(
        provider_from="deepseek", provider_to="deepseek")
