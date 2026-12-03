"""v6.10 画像级 provider 覆盖（折中方案落地）。

覆盖：
1. .env 覆盖生效：REASONING_PROVIDER 等改画像 → provider，角色 → 画像仍冻结
2. 缺省回落冻结值；空白/未设置忽略
3. 覆盖进 routing_table_hash → 切换即切段（旧 provider 评分与新 provider 评分不可混比）
4. 覆盖值必须是已声明的 provider，否则 validate 硬失败
5. 显式传入 mapping 的优先级高于 .env（部署注入仍可整体覆盖）
6. 角色 → 画像不可被 .env 改动（方法论层冻结）
"""
import os
from unittest.mock import patch

import pytest

from quant_swarm.core.llm import (
    PROFILE_PROVIDER, resolve_provider, routing_table_hash,
    effective_profile_mapping, validate_routing_table,
    RoutingViolationError,
)


def test_env_override_changes_provider_but_keeps_role_profile():
    # reasoning 画像默认 deepseek → 用 env 切到 qwen；角色 narrator 仍属 reasoning
    with patch.dict(os.environ, {"REASONING_PROVIDER": "qwen"}, clear=True):
        decision = resolve_provider("narrator")
    assert decision.provider == "qwen"
    assert decision.role_profile == "reasoning"  # 角色 → 画像不变


def test_env_override_affects_all_roles_in_same_profile():
    # reasoning 画像下所有角色都切到 qwen
    with patch.dict(os.environ, {"REASONING_PROVIDER": "qwen"}, clear=True):
        for role in ("narrator", "analyst_technical", "debate_bull", "codegen"):
            assert resolve_provider(role).provider == "qwen"


def test_default_falls_back_to_frozen_mapping():
    with patch.dict(os.environ, {}, clear=True):
        m = effective_profile_mapping()
    assert m == PROFILE_PROVIDER
    assert resolve_provider("narrator").provider == "deepseek"
    assert resolve_provider("debate_bear").provider == "openai"
    assert resolve_provider("proxy_screen").provider == "qwen"


def test_blank_env_value_is_ignored():
    with patch.dict(os.environ, {"REASONING_PROVIDER": "  "}, clear=True):
        assert effective_profile_mapping() == PROFILE_PROVIDER
        assert resolve_provider("narrator").provider == "deepseek"


def test_override_changes_routing_table_hash():
    base = routing_table_hash()
    with patch.dict(os.environ, {"REASONING_PROVIDER": "qwen"}, clear=True):
        overridden = routing_table_hash()
    assert base != overridden


def test_override_switches_segment_via_hash_change():
    """切换 provider 后 table_hash 变化 → 路由快照逐位不同 → 评分序列切段。"""
    with patch.dict(os.environ, {}, clear=True):
        d1 = resolve_provider("narrator")
    with patch.dict(os.environ, {"REASONING_PROVIDER": "qwen"}, clear=True):
        d2 = resolve_provider("narrator")
    assert d1.provider != d2.provider
    assert d1.table_hash != d2.table_hash


def test_unknown_provider_override_is_rejected():
    # reasoning 覆盖成未声明的 provider → validate 硬失败
    with patch.dict(os.environ, {"REASONING_PROVIDER": "gemini"}, clear=True):
        with pytest.raises(RoutingViolationError):
            resolve_provider("narrator",
                             available_providers={"openai", "deepseek", "qwen"})


def test_explicit_mapping_overrides_env():
    """部署注入的显式 mapping 优先于 .env（保留整体注入钩子）。"""
    with patch.dict(os.environ, {"REASONING_PROVIDER": "qwen"}, clear=True):
        decision = resolve_provider("narrator", mapping={"reasoning": "openai"})
    assert decision.provider == "openai"


def test_role_profile_is_not_env_overridable():
    """角色 → 画像 无 env 通道：即使设了 env，narrator 仍属 reasoning。"""
    with patch.dict(os.environ, {
        "CHEAP_PROVIDER": "deepseek",
    }, clear=True):
        # proxy_screen 属 cheap 画像，切到 deepseek；narrator 不受影响
        assert resolve_provider("proxy_screen").provider == "deepseek"
        assert resolve_provider("narrator").provider == "deepseek"  # 仍 reasoning 默认
        assert resolve_provider("narrator").role_profile == "reasoning"
        assert resolve_provider("proxy_screen").role_profile == "cheap"
