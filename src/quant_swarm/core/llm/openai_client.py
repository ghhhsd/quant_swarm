"""OpenAIClient（v5.1：真实 OpenAI Chat Completions 实现）。

接口出处：https://platform.openai.com/docs/api-reference/chat
依赖：openai Python SDK（PyPI `openai`）。

关键设计：
1. 与 LLMClient 抽象对齐，返回 LLMCallRecord。
2. 不做隐式重试——重试由 AuditedLLMClient / Orchestrator 显式控制。
3. 每次调用记录完整 prompt / output / tokens，供事件溯源。
"""
from typing import Optional
import hashlib
import json

from openai import OpenAI

from main_tier.l2_agents.llm_client import LLMClient, LLMCallRecord


class OpenAIClient(LLMClient):
    """OpenAI Chat Completions 客户端。"""

    def __init__(self, api_key: str, model: str = "gpt-4o",
                 base_url: Optional[str] = None):
        # base_url 允许指向代理或兼容网关；不传则用 OpenAI 默认
        self.client = OpenAI(api_key=api_key, base_url=base_url)
        self.model = model

    def complete(self, prompt: str, *, role: str,
                 temperature: float = 0.7,
                 max_tokens: int = 1024,
                 seed: Optional[int] = None) -> LLMCallRecord:
        """发起 Chat Completions 调用。"""
        kwargs = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if seed is not None:
            kwargs["seed"] = seed

        try:
            resp = self.client.chat.completions.create(**kwargs)
        except Exception as e:
            # 不做隐式重试；失败直接抛，由上层 AgentFailure 路由
            raise RuntimeError(f"OpenAI 调用失败: {e}")

        output = resp.choices[0].message.content or ""
        usage = resp.usage

        return LLMCallRecord(
            agent_role=role,
            model=self.model,
            temperature=temperature,
            prompt=prompt,
            output=output,
            tokens_in=usage.prompt_tokens if usage else len(prompt) // 4,
            tokens_out=usage.completion_tokens if usage else len(output) // 4,
            seed=seed,
        )