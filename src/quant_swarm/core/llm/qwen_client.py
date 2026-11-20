"""QwenClient（v5.1：阿里云百炼 OpenAI 兼容模式）。

接口出处：https://help.aliyun.com/zh/model-studio/
- 环境变量：DASHSCOPE_API_KEY [citation:3][citation:12]
- base_url 分地域：
  - 新加坡：https://dashscope-intl.aliyuncs.com/compatible-mode/v1 [citation:3]
  - 北京：https://dashscope.aliyuncs.com/compatible-mode/v1 [citation:3]
- 也支持工作空间专属域名（Agent API）[citation:8][citation:12]

关键设计：
1. 通过 OpenAI SDK 的 base_url 指向百炼兼容端点。
2. model 传百炼模型名（如 qwen-plus / qwen-max）。
3. 不做隐式重试。
"""
from typing import Optional

from openai import OpenAI

from main_tier.l2_agents.llm_client import LLMClient, LLMCallRecord


class QwenClient(LLMClient):
    """Qwen（百炼）客户端。"""

    # 新加坡地域默认（国际站）；北京地域改为 dashscope.aliyuncs.com
    DEFAULT_BASE_URL = (
        "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"
    )

    def __init__(self, api_key: str, model: str = "qwen-plus",
                 base_url: Optional[str] = None):
        self.client = OpenAI(
            api_key=api_key,
            base_url=base_url or self.DEFAULT_BASE_URL,
        )
        self.model = model

    def complete(self, prompt: str, *, role: str,
                 temperature: float = 0.7,
                 max_tokens: int = 1024,
                 seed: Optional[int] = None) -> LLMCallRecord:
        """发起 Qwen Chat Completions 调用。"""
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
            raise RuntimeError(f"Qwen 调用失败: {e}")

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