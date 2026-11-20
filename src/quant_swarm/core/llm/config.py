"""Provider 配置（v5.2：差异全部收敛为配置）。

关键设计：
1. 三家共用 OpenAICompatibleAdapter，差异只在 base_url / key / model / Capabilities。
2. 只依赖三家交集（chat/completions + messages + temperature/top_p/max_tokens + usage）。
3. 厂商特有参数必须在 Capabilities 声明，否则内核拒绝透传。
4. 密钥只从 env/KMS 取，绝不入代码与日志。
"""
import os
from dataclasses import dataclass
from typing import Dict, Optional


@dataclass(frozen=True)
class Capabilities:
    """厂商能力声明（v5.2）。"""
    supports_json_object: bool = True
    supports_tools: bool = True
    supports_reasoning: bool = False
    supports_logprobs: bool = False


@dataclass(frozen=True)
class ProviderConfig:
    """Provider 配置。"""
    name: str                 # "openai" | "deepseek" | "qwen"
    base_url: str
    api_key_env: str          # 密钥只从 env/KMS 取
    model_alias: str          # 逻辑别名
    pinned_model: str         # 冻结的具体模型标识（可重算性前提）
    capabilities: Capabilities
    max_concurrency: int = 4
    rpm: int = 600
    timeout_s: float = 120.0


# TODO(v5.3): 把 pinned_model 替换为当前官方文档的实际模型名
#   - 为什么现在不做: 模型名随版本演进，代码里不应硬编码。
#   - 预期补的阶段: P0（接入真实 API 时）
#   - 关联组件: ProviderConfig
PROVIDERS: Dict[str, ProviderConfig] = {
    "openai": ProviderConfig(
        name="openai",
        base_url="https://api.openai.com/v1",
        api_key_env="OPENAI_API_KEY",
        model_alias="gpt-main",
        pinned_model="gpt-4o-2024-xx",   # TODO: 替换为实际模型名
        capabilities=Capabilities(
            supports_json_object=True, supports_tools=True,
            supports_reasoning=False, supports_logprobs=True,
        ),
    ),
    "deepseek": ProviderConfig(
        name="deepseek",
        base_url="https://api.deepseek.com/v1",
        api_key_env="DEEPSEEK_API_KEY",
        model_alias="ds-main",
        pinned_model="deepseek-chat",
        capabilities=Capabilities(
            supports_json_object=True, supports_tools=True,
            supports_reasoning=True, supports_logprobs=False,
        ),
    ),
    "qwen": ProviderConfig(
        name="qwen",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        api_key_env="QWEN_API_KEY",
        model_alias="qwen-main",
        pinned_model="qwen-plus",
        capabilities=Capabilities(
            supports_json_object=True, supports_tools=True,
            supports_reasoning=True, supports_logprobs=False,
        ),
    ),
}


def get_provider_config(name: str) -> ProviderConfig:
    """获取 Provider 配置。"""
    if name not in PROVIDERS:
        raise ValueError(f"未知 provider: {name}，可选: {list(PROVIDERS.keys())}")
    return PROVIDERS[name]


def get_api_key(cfg: ProviderConfig) -> str:
    """获取 API Key（只从 env 取）。"""
    key = os.environ.get(cfg.api_key_env)
    if not key:
        raise ValueError(f"环境变量 {cfg.api_key_env} 未设置")
    return key