"""v6.12 画像级 model 覆盖（二元定制：画像 = provider + model）。

覆盖：
1. 画像级 model 覆盖生效：REASONING_MODEL 等改画像 → model，decision.model 返回
2. 缺省回落：未设置画像级 model 时 decision.model 为空串（交 provider 层兜底）
3. 同 provider 不同画像不同 model（v6.7 的死穴，本次解决）
4. 画像级 model 进 routing_table_hash → 换 model 即切段
5. 显式传入 models 的优先级高于 .env
6. 空白值忽略
7. 画像级 model 不影响角色 → 画像（方法论层仍冻结）
"""
import os
from unittest.mock import patch

import pytest

from quant_swarm.core.llm import (
    PROFILE_MODEL_ENV, resolve_provider, routing_table_hash,
    effective_profile_model,
)


def test_profile_model_env_override_sets_decision_model():
    with patch.dict(os.environ, {"REASONING_MODEL": "deepseek-reasoner"},
                    clear=True):
        decision = resolve_provider("narrator")
    assert decision.model == "deepseek-reasoner"
    assert decision.provider == "deepseek"  # provider 不受影响


def test_profile_model_defaults_to_empty_string():
    """未设置画像级 model 时，decision.model 为空串，交 provider 层兜底。"""
    with patch.dict(os.environ, {}, clear=True):
        decision = resolve_provider("narrator")
    assert decision.model == ""


def test_same_provider_different_model_per_profile():
    """核心能力：同 provider 不同画像用不同 model（v6.7 死穴的解法）。"""
    with patch.dict(os.environ, {
        "REASONING_PROVIDER": "deepseek",
        "REASONING_MODEL": "deepseek-reasoner",
        "CHEAP_PROVIDER": "deepseek",
        "CHEAP_MODEL": "deepseek-chat",
    }, clear=True):
        reasoning = resolve_provider("narrator")
        cheap = resolve_provider("proxy_screen")
    # 同 provider，但 model 不同
    assert reasoning.provider == "deepseek"
    assert cheap.provider == "deepseek"
    assert reasoning.model == "deepseek-reasoner"
    assert cheap.model == "deepseek-chat"
    assert reasoning.model != cheap.model


def test_profile_model_changes_routing_table_hash():
    base = routing_table_hash()
    with patch.dict(os.environ, {"REASONING_MODEL": "deepseek-reasoner"},
                    clear=True):
        overridden = routing_table_hash()
    assert base != overridden


def test_profile_model_switches_segment_via_hash_change():
    with patch.dict(os.environ, {}, clear=True):
        d1 = resolve_provider("narrator")
    with patch.dict(os.environ, {"REASONING_MODEL": "deepseek-reasoner"},
                    clear=True):
        d2 = resolve_provider("narrator")
    assert d1.model == ""
    assert d2.model == "deepseek-reasoner"
    assert d1.table_hash != d2.table_hash


def test_explicit_models_overrides_env():
    """部署注入的显式 models 优先于 .env。"""
    with patch.dict(os.environ, {"REASONING_MODEL": "deepseek-reasoner"},
                    clear=True):
        decision = resolve_provider(
            "narrator", models={"reasoning": "custom-model"})
    assert decision.model == "custom-model"


def test_blank_model_env_is_ignored():
    with patch.dict(os.environ, {"REASONING_MODEL": "  "}, clear=True):
        assert effective_profile_model() == {}
        assert resolve_provider("narrator").model == ""


def test_profile_model_does_not_change_role_profile():
    """画像级 model 只改 model，不改角色 → 画像（方法论层冻结）。"""
    with patch.dict(os.environ, {"REASONING_MODEL": "deepseek-reasoner"},
                    clear=True):
        decision = resolve_provider("narrator")
    assert decision.role_profile == "reasoning"


def test_profile_model_env_keys_are_defined():
    """PROFILE_MODEL_ENV 覆盖三个画像。"""
    assert set(PROFILE_MODEL_ENV) == {"reasoning", "diverse", "cheap"}
    assert PROFILE_MODEL_ENV["reasoning"] == "REASONING_MODEL"
    assert PROFILE_MODEL_ENV["diverse"] == "DIVERSE_MODEL"
    assert PROFILE_MODEL_ENV["cheap"] == "CHEAP_MODEL"


def test_profile_model_reaches_audited_client_stub(tmp_path):
    """画像级 model 贯通到内核：decision.model 覆盖 provider 层默认 model。

    通过桩后端验证：设置 REASONING_MODEL 后，narrator 调用落盘的 served_model
    应等于画像级 model（而非 deepseek 的 pinned_model=deepseek-chat）。
    """
    from quant_swarm.core.event_log import SqliteEventLog
    from quant_swarm.core.llm import create_llm_client
    from quant_swarm.main_tier.l2_agents.llm_client import StubLLMClient

    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    client = create_llm_client(
        event_log=log,
        enforce_role_routing=True,
        stub_backend=StubLLMClient("stub", seed=7),
    )
    with patch.dict(os.environ, {"REASONING_MODEL": "deepseek-reasoner"},
                    clear=True):
        resp = client.complete_sync(
            messages=[{"role": "user", "content": "x"}],
            role="narrator", trace_id="t-model",
        )
    assert resp.ok is True
    # 桩路径把 effective_model 作为 served_model 回填
    assert resp.served_model == "deepseek-reasoner"
    # 落盘事件里 served_model 也应是画像级 model
    completed = [e for e in log.events
                 if e.event_type == "llm_call_completed"][0]
    assert completed.payload["served_model"] == "deepseek-reasoner"
