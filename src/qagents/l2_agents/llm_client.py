"""
LLM 客户端抽象。

设计要点：
1. 所有 Agent 通过此接口调用 LLM，不直接依赖 SDK。
2. 异构校验靠"给不同 Agent 注入不同 client 实例"实现，而非硬编码模型名。
3. 每次调用返回完整记录（prompt/model/temperature/output/tokens），
   供 L6 事件溯源（路 A）使用。
"""
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Optional, Dict, Any
import hashlib
import json
import threading


@dataclass
class LLMCallRecord:
    """单次 LLM 调用的完整记录（路 A：写入事件流，物化视图不重跑）。"""
    agent_role: str            # analyst_technical / analyst_fundamental / debate_bull / ...
    model: str
    temperature: float
    prompt: str
    output: str
    tokens_in: int
    tokens_out: int
    seed: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "agent_role": self.agent_role,
            "model": self.model,
            "temperature": self.temperature,
            "prompt": self.prompt,
            "output": self.output,
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "seed": self.seed,
        }

    def content_hash(self) -> str:
        return hashlib.sha256(
            json.dumps(self.to_dict(), sort_keys=True).encode()
        ).hexdigest()


class LLMClient(ABC):
    """LLM 客户端抽象。"""

    @abstractmethod
    def complete(self, prompt: str, *, role: str,
                 temperature: float = 0.7,
                 max_tokens: int = 1024,
                 seed: Optional[int] = None) -> LLMCallRecord:
        """返回完整调用记录。"""
        ...


class StubLLMClient(LLMClient):
    """
    零成本桩客户端：用确定性规则模拟 LLM 输出。
    测试与合成数据跑通时使用；真实部署替换为 OpenAIClient 等。
    """

    def __init__(self, model: str = "stub", seed: int = 42):
        self.model = model
        self._seed = seed
        self._counter = 0
        self._counter_lock = threading.Lock()  # Q135：并发 analyst 共用桩计数器

    def complete(self, prompt: str, *, role: str,
                 temperature: float = 0.7,
                 max_tokens: int = 1024,
                 seed: Optional[int] = None) -> LLMCallRecord:
        with self._counter_lock:
            self._counter += 1
            counter = self._counter
        s = seed if seed is not None else self._seed
        h = int(hashlib.md5(
            f"{prompt}{role}{s}{counter}".encode()).hexdigest(), 16)

        # 按角色生成确定性输出（真实 LLM 的输出格式在此模拟）
        if role.startswith("analyst"):
            output = json.dumps({
                "view": "bullish" if h % 3 != 0 else "bearish",
                "confidence": round((h % 100) / 100, 2),
                "evidence": [f"evidence_{i}" for i in range(1 + h % 3)],
            }, ensure_ascii=False)
        elif role.startswith("debate"):
            side = "bull" if "bull" in role else "bear"
            output = json.dumps({
                "argument": f"{side} argument based on {h % 7}",
                "strength": round((h % 100) / 100, 2),
                "rebuttal_target": f"point_{h % 5}",
            }, ensure_ascii=False)
        elif role == "codegen":
            # 从 prompt 中提取 family 关键词，生成受限 DSL 表达式
            family = "momentum"
            for f in ("momentum", "volatility", "value", "liquidity"):
                if f in prompt:
                    family = f
                    break
            templates = {
                "momentum": ["ts_mean(returns, 20) - ts_mean(returns, 60)",
                             "ts_mean(returns, 5) - ts_mean(returns, 20)"],
                "volatility": ["ts_std(returns, 20)", "ts_std(returns, 60)"],
                "value": ["1.0 / pe_ratio", "zscore(1.0 / pe_ratio)"],
                "liquidity": ["ts_mean(turnover, 20)", "ts_mean(turnover, 60)"],
            }
            expr = templates[family][h % len(templates[family])]
            output = json.dumps({
                "expression": expr,
                "family": family,
                "rationale": f"{family} mechanism rationale",
            }, ensure_ascii=False)
        elif role == "planner":
            output = json.dumps({
                "target_functions": ["ts_mean"],
                "target_fields": ["returns"],
                "expected_direction": "long",
                "out_of_scope": ["不使用 PE"],
                "rationale": "动量延续",
            }, ensure_ascii=False)
        elif role in ("validator", "semantic_probe"):
            # v6.11：异构 LLM 校验器归位为语义探针（semantic_probe）。
            # 保留 validator 兼容旧测试桩。
            output = json.dumps({
                "mechanism_valid": True,
                "data_observable": True,
                "counterexamples": [],
                "verdict": "pass",
                "reason": "机制成立",
            }, ensure_ascii=False)
        elif role == "causal_isolation":
            output = "动量延续效应"
        elif role == "narrator":
            # v5.6：Narrator 用审计客户端调用，role=narrator。
            # 输出须能被 Narrative 结构消费（三要素：机制/可观测变量/预期符号）。
            family = "momentum"
            for f in ("momentum", "volatility", "value", "liquidity"):
                if f in prompt:
                    family = f
                    break
            # Q139：stub 叙事必须显式声明 DSL 合法字段，与真实 Narrator 契约一致
            # （STUB 不计 N、不晋升，但必须能过叙事门与粗筛，保持 replay 幂等）。
            family_fields = {
                "momentum": ["returns"],
                "volatility": ["returns", "close"],
                "value": ["pe_ratio", "pb_ratio"],
                "liquidity": ["turnover", "volume"],
            }.get(family, ["returns"])
            output = json.dumps({
                "direction": "long",
                "conditions": ["正常市场", "流动性充足"],
                "decay": "persistent",
                "observable_fields": family_fields,
                "economic_logic": (
                    f"{family} 机制：可观测变量与收益存在稳定的经济联系，"
                    "在资金约束下被逐步定价"
                ),
                "falsifiable_statement": (
                    f"若 {family} 代理变量与前瞻收益的截面 IC 在样本外不显著，"
                    "则本叙事被证伪"
                ),
            }, ensure_ascii=False)
        else:
            output = json.dumps({"raw": "unknown role"}, ensure_ascii=False)

        return LLMCallRecord(
            agent_role=role,
            model=self.model,
            temperature=temperature,
            prompt=prompt,
            output=output,
            tokens_in=max(1, len(prompt) // 4),
            tokens_out=max(1, len(output) // 4),
            seed=s,
        )


def as_audited_client(llm, event_log=None):
    """把旧 LLMClient（如 StubLLMClient）适配为 AuditedLLMClient。

    - 传入的已是 AuditedLLMClient → 原样返回（生产路径）。
    - 传入旧 LLMClient → 作为 stub_backend 包装，走完整审计链路
      （指纹/快照/事件/限流全生效），兼容旧测试与本地桩运行。
    """
    from qllm import AuditedLLMClient, create_llm_client
    if isinstance(llm, AuditedLLMClient):
        return llm
    # 这是旧 LLMClient 的兼容适配器，不是生产选路入口：显式关闭角色路由
    # 强制，避免旧测试里的 "validator" 等语义角色被 INVARIANT_REFEREE 守卫
    # 误拦。生产路径（AuditedLLMClient 直传 / create_llm_client）默认强制。
    return create_llm_client(
        event_log=event_log, stub_backend=llm, enforce_role_routing=False)


class OpenAIClient(LLMClient):
    """
    真实 OpenAI 客户端桩（接入时实现）。
    注意：异构校验要求此 client 与 semantic_probe 的 client 不同源/不同温度。
    """

    def __init__(self, api_key: str, model: str = "gpt-4o"):
        self.api_key = api_key
        self.model = model

    def complete(self, prompt: str, *, role: str,
                 temperature: float = 0.7,
                 max_tokens: int = 1024,
                 seed: Optional[int] = None) -> LLMCallRecord:
        # TODO: 接入真实 SDK。以下为接口签名占位。
        raise NotImplementedError(
            "接入真实 LLM 时实现：调用 SDK，返回 LLMCallRecord"
        )