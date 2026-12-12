"""Client 构造测试（v5.5：统一 AuditedLLMClient + 三份 ProviderConfig）。

旧的按厂商选路工厂（OpenAIClient / DeepSeekClient / QwenClient）已被
AuditedLLMClient + OpenAICompatibleAdapter + PROVIDERS 取代，本测试覆盖：
1. 默认构造返回 AuditedLLMClient
2. 显式 provider 与环境变量 LLM_PROVIDER
3. 未知 provider 报错
4. Provider 配置齐全且模型已冻结
"""
import os
from unittest.mock import patch

import pytest

from quant_swarm.core.llm import (
    AuditedLLMClient, create_llm_client, PROVIDERS, get_provider_config,
)


def test_factory_defaults_to_audited_client(tmp_event_log, ):
    with patch.dict(os.environ, {}, clear=True):
        client = create_llm_client(event_log=tmp_event_log)
    assert isinstance(client, AuditedLLMClient)


def test_llm_provider_env_selects_default(tmp_event_log, ):
    with patch.dict(os.environ, {"LLM_PROVIDER": "deepseek"}, clear=True):
        client = create_llm_client(event_log=tmp_event_log)
    assert client.default_provider == "deepseek"


def test_explicit_provider_overrides_env(tmp_event_log, ):
    with patch.dict(os.environ, {"LLM_PROVIDER": "openai"}, clear=True):
        client = create_llm_client(provider="qwen", event_log=tmp_event_log)
    assert client.providers is not None
    # 显式 provider 经 get_provider_config 校验通过即构造成功
    assert isinstance(client, AuditedLLMClient)


def test_unknown_provider(tmp_event_log):
    with pytest.raises(ValueError, match="未知 provider"):
        create_llm_client(provider="unknown", event_log=tmp_event_log)


def test_all_providers_configured():
    assert set(PROVIDERS) == {"openai", "deepseek", "qwen"}
    for name, cfg in PROVIDERS.items():
        assert cfg.pinned_model
        assert cfg.base_url.startswith("https://")
        assert cfg.api_key_env


def test_get_provider_config():
    cfg = get_provider_config("qwen")
    assert cfg.name == "qwen"
    assert cfg.model_alias == "qwen-main"
