"""OpenAI 兼容适配器（v5.2：三家共用）。

关键设计：
1. 一个适配器，三份配置。
2. 只透传 Capabilities 声明的参数。
3. 不隐式重试（重试由 RetryPolicy 显式驱动）。
"""
import json
from typing import Dict, Any, Optional

from qllm.config import ProviderConfig, get_api_key
from qllm.errors import ProviderError


class OpenAICompatibleAdapter:
    """OpenAI 兼容适配器（三家共用）。"""

    def __init__(self, cfg: ProviderConfig):
        self.cfg = cfg

    async def chat(self, payload: Dict[str, Any],
                   http_client) -> Dict[str, Any]:
        """
        发送 chat/completions 请求。

        payload：已构造好的请求体（含 messages / temperature 等）
        http_client：httpx.AsyncClient 或等价接口
        """
        headers = {
            "Authorization": f"Bearer {get_api_key(self.cfg)}",
            "Content-Type": "application/json",
        }
        # v6.12/Q134：优先使用内核传入的画像级生效模型（与请求指纹逐位一致）；
        # 缺省才回落 provider 层 cfg.effective_model()，防止画像级 .env 覆盖
        # 在真实 HTTP 路径被静默忽略（如 REASONING_MODEL=qwen3.7-plus 被
        # pinned_model=qwen-plus 顶替）。
        body = {
            "model": payload.get("model") or self.cfg.effective_model(),
            "messages": payload["messages"],
            "temperature": payload.get("temperature", 0.0),
            "top_p": payload.get("top_p", 1.0),
            "max_tokens": payload.get("max_tokens", 4096),
        }
        # 只透传 Capabilities 声明的参数
        if payload.get("json_mode") and self.cfg.capabilities.supports_json_object:
            body["response_format"] = {"type": "json_object"}
        if payload.get("tools") and self.cfg.capabilities.supports_tools:
            body["tools"] = payload["tools"]
        # 厂商特有参数：未声明则拒绝透传
        for extra_key in payload.get("extra_params", {}):
            if extra_key not in ("reasoning", "logprobs"):
                raise ProviderError(
                    self.cfg.name, 400,
                    f"参数 {extra_key} 未在 Capabilities 声明，拒绝透传")
        if payload.get("extra_params", {}).get("reasoning"):
            if not self.cfg.capabilities.supports_reasoning:
                raise ProviderError(
                    self.cfg.name, 400,
                    "reasoning 未声明支持，拒绝透传")

        r = await http_client.post(
            f"{self.cfg.base_url}/chat/completions",
            json=body, headers=headers,
            timeout=self.cfg.timeout_s,
        )
        if r.status_code >= 400:
            raise ProviderError(
                self.cfg.name, r.status_code, r.text[:500])
        return r.json()

    async def list_models(self, http_client) -> Dict[str, str]:
        """拉取 /models 接口，返回 {model_id: display_name}（v6.13）。

        用于滚动别名治理：display_name 是大版本号（如 "DeepSeek-V4.1-Flash"），
        比响应里的 served_model（返回别名）更细一层，可探测大版本漂移。
        失败（非 200）返回空 dict，由调用方决定是否降级为「无信号」。
        """
        headers = {
            "Authorization": f"Bearer {get_api_key(self.cfg)}",
            "Content-Type": "application/json",
        }
        try:
            r = await http_client.get(
                f"{self.cfg.base_url}/models", headers=headers,
                timeout=self.cfg.timeout_s,
            )
        except Exception:
            return {}
        if r.status_code >= 400:
            return {}
        data = r.json().get("data", []) or []
        return {
            m.get("id", ""): (m.get("name") or m.get("id") or "")
            for m in data if isinstance(m, dict)
        }