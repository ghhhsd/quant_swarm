"""Provider 配置（v5.2：差异全部收敛为配置）。

关键设计：
1. 三家共用 OpenAICompatibleAdapter，差异只在 base_url / key / model / Capabilities。
2. 只依赖三家交集（chat/completions + messages + temperature/top_p/max_tokens + usage）。
3. 厂商特有参数必须在 Capabilities 声明，否则内核拒绝透传。
4. 密钥只从 env/KMS 取，绝不入代码与日志。
"""
import os
from dataclasses import dataclass
from typing import Dict, List, Optional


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
    pinned_model: str         # 默认模型标识（可被 model_env 覆盖）
    capabilities: Capabilities
    model_env: str = ""       # 可覆盖 pinned_model 的环境变量名（v6.7）
    max_concurrency: int = 4
    rpm: int = 600
    timeout_s: float = 120.0
    # v6.13 滚动别名治理：pinned_model / model_env 指向的是「滚动别名」时置
    # True。滚动别名（如 deepseek-flash、qwen-plus）请求名不变、底层模型随
    # 官方升级静默变化，且响应 served_model 也原样返回别名，靠 served_model
    # 探测不到漂移；需走「/models 的 name 字段对账」治理（见 model_lineage
    # 的 observe_serve_name）。固定 id（如 gpt-4o-2024-11-20）置 False。
    rolling_alias: bool = False

    def effective_model(self) -> str:
        """实际生效的模型名：model_env 有值则覆盖，否则回落 pinned_model。

        v6.7：模型名可经 .env 覆盖（不改代码切模型）。覆盖后的模型名会作为
        requested_model 进入指纹与血统 key，自动切到新的评分段，保证可重算。
        """
        if self.model_env:
            override = os.environ.get(self.model_env, "").strip()
            if override:
                return override
        return self.pinned_model


# 三家 provider 的 pinned_model：deepseek/qwen 已接真实 API，用当前官方模型名
# （deepseek-flash 为滚动别名、qwen-plus 为通用名，均置 rolling_alias=True 走
# v6.13 的 name 对账治理）；openai 尚未接入真实 key，pinned_model 用官方固定日期
# 快照 id（gpt-4o-2024-11-20，可钉死、非滚动），待接入时若换模型经 model_env 覆盖。
PROVIDERS: Dict[str, ProviderConfig] = {
    "openai": ProviderConfig(
        name="openai",
        base_url="https://api.openai.com/v1",
        api_key_env="OPENAI_API_KEY",
        model_alias="gpt-main",
        pinned_model="gpt-4o-2024-11-20",
        model_env="OPENAI_MODEL",
        capabilities=Capabilities(
            supports_json_object=True, supports_tools=True,
            supports_reasoning=False, supports_logprobs=True,
        ),
        # 固定日期 id（gpt-4o-2024-11-20）可钉死，非滚动别名
        rolling_alias=False,
    ),
    "deepseek": ProviderConfig(
        name="deepseek",
        base_url="https://api.deepseek.com/v1",
        api_key_env="DEEPSEEK_API_KEY",
        model_alias="ds-main",
        pinned_model="deepseek-flash",
        model_env="DEEPSEEK_MODEL",
        capabilities=Capabilities(
            supports_json_object=True, supports_tools=True,
            supports_reasoning=True, supports_logprobs=False,
        ),
        # deepseek-chat / deepseek-flash 是滚动别名，底层随官方静默升级
        rolling_alias=True,
    ),
    "qwen": ProviderConfig(
        name="qwen",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        api_key_env="DASHSCOPE_API_KEY",
        model_alias="qwen-main",
        pinned_model="qwen-plus",
        model_env="QWEN_MODEL",
        capabilities=Capabilities(
            supports_json_object=True, supports_tools=True,
            supports_reasoning=True, supports_logprobs=False,
        ),
        # qwen-plus / qwen-flash 是通用名（滚动），版本化名可能被端点归一化
        rolling_alias=True,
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


def check_api_keys(providers=None) -> Dict[str, bool]:
    """启动期显式检查各 provider 密钥是否就位。

    不返回密钥值本身，只返回 {provider: 是否已配置}，供启动阶段给出清晰
    报错（缺哪个 key 一目了然），避免跑到一半才抛 ValueError。

    v6.6：对齐 .env 实际键名（qwen 用 DASHSCOPE_API_KEY）。
    """
    providers = providers or PROVIDERS
    return {
        name: bool(os.environ.get(cfg.api_key_env))
        for name, cfg in providers.items()
    }


def missing_api_keys(providers=None) -> List[str]:
    """返回缺失密钥的 provider 名列表（空列表 = 全部就位）。"""
    return [name for name, ok in check_api_keys(providers).items() if not ok]