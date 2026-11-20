"""Client 选路测试。

覆盖：
1. 无 LLM_PROVIDER → 回退 Stub
2. openai → OpenAIClient
3. deepseek → DeepSeekClient
4. qwen → QwenClient
5. 未知 provider 报错
6. 缺 API Key 报错
"""
import os
import pytest
from unittest.mock import patch

from core.llm import (
    create_llm_client, OpenAIClient, DeepSeekClient, QwenClient,
)
from main_tier.l2_agents.llm_client import StubLLMClient


def test_no_provider_falls_back_to_stub():
    """无 LLM_PROVIDER 回退 Stub。"""
    with patch.dict(os.environ, {}, clear=True):
        client = create_llm_client()
        assert isinstance(client, StubLLMClient)


def test_openai_provider():
    """LLM_PROVIDER=openai → OpenAIClient。"""
    with patch.dict(os.environ, {
        "LLM_PROVIDER": "openai",
        "OPENAI_API_KEY": "sk-test",
    }, clear=True):
        client = create_llm_client()
        assert isinstance(client, OpenAIClient)
        assert client.model == "gpt-4o"


def test_deepseek_provider():
    """LLM_PROVIDER=deepseek → DeepSeekClient。"""
    with patch.dict(os.environ, {
        "LLM_PROVIDER": "deepseek",
        "DEEPSEEK_API_KEY": "sk-test",
    }, clear=True):
        client = create_llm_client()
        assert isinstance(client, DeepSeekClient)
        assert client.model == "deepseek-flash"


def test_qwen_provider():
    """LLM_PROVIDER=qwen → QwenClient。"""
    with patch.dict(os.environ, {
        "LLM_PROVIDER": "qwen",
        "DASHSCOPE_API_KEY": "sk-test",
    }, clear=True):
        client = create_llm_client()
        assert isinstance(client, QwenClient)
        assert client.model == "qwen-plus"


def test_unknown_provider():
    """未知 provider 报错。"""
    with patch.dict(os.environ, {
        "LLM_PROVIDER": "unknown",
    }, clear=True):
        with pytest.raises(ValueError, match="未知 LLM_PROVIDER"):
            create_llm_client()


def test_missing_api_key():
    """缺 API Key 报错。"""
    with patch.dict(os.environ, {
        "LLM_PROVIDER": "openai",
    }, clear=True):
        with pytest.raises(ValueError, match="OPENAI_API_KEY"):
            create_llm_client()


def test_model_override():
    """LLM_MODEL 覆盖默认模型。"""
    with patch.dict(os.environ, {
        "LLM_PROVIDER": "deepseek",
        "DEEPSEEK_API_KEY": "sk-test",
        "LLM_MODEL": "deepseek-v4-pro",
    }, clear=True):
        client = create_llm_client()
        assert client.model == "deepseek-v4-pro"


def test_explicit_provider_overrides_env():
    """显式参数优先于环境变量。"""
    with patch.dict(os.environ, {
        "LLM_PROVIDER": "openai",
        "OPENAI_API_KEY": "sk-test",
        "DEEPSEEK_API_KEY": "sk-test",
    }, clear=True):
        client = create_llm_client(provider="deepseek")
        assert isinstance(client, DeepSeekClient)