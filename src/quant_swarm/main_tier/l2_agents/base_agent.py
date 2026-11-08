"""
Agent 基类：统一治理 + 调用记录 + 失败分类。
"""
from abc import ABC, abstractmethod
from typing import List, Dict, Any, Optional
import json

from main_tier.l2_agents.llm_client import LLMClient, LLMCallRecord
from main_tier.l2_agents.schema import validate_schema
from main_tier.l0_governance.quota import BudgetExceeded
from main_tier.l1_favor.failure import FailureType


class AgentFailure(Exception):
    """Agent 失败异常。"""
    def __init__(self, failure_type: FailureType, message: str):
        super().__init__(message)
        self.failure_type = failure_type
        self.message = message


class BaseAgent(ABC):
    """Agent 基类。"""

    role: str = "base"
    default_temperature: float = 0.7
    max_tokens: int = 1024

    def __init__(self, llm: LLMClient, governance):
        self.llm = llm
        self.gov = governance
        self.calls: List[LLMCallRecord] = []

    def _call_llm(self, prompt: str, *, temperature: Optional[float] = None,
                  seed: Optional[int] = None) -> LLMCallRecord:
        temp = temperature if temperature is not None else self.default_temperature
        estimated_tokens = max(1, len(prompt) // 2 + self.max_tokens)
        try:
            self.gov.consume_token(estimated_tokens)
        except BudgetExceeded as e:
            raise AgentFailure(FailureType.DATA, f"Token 配额不足: {e}")

        try:
            record = self.llm.complete(
                prompt, role=self.role, temperature=temp,
                max_tokens=self.max_tokens, seed=seed,
            )
        except Exception as e:
            raise AgentFailure(FailureType.LOGIC, f"LLM 调用失败: {e}")

        self.calls.append(record)
        return record

    @staticmethod
    def _parse_json_output(output: str, schema: dict) -> Dict[str, Any]:
        try:
            obj = json.loads(output)
        except json.JSONDecodeError as e:
            raise AgentFailure(FailureType.SYNTAX, f"LLM 输出非合法 JSON: {e}")
        ok, reason = validate_schema(obj, schema)
        if not ok:
            raise AgentFailure(FailureType.SYNTAX, f"schema 校验失败: {reason}")
        return obj

    def call_hashes(self) -> List[str]:
        return [c.content_hash() for c in self.calls]

    def reset_calls(self) -> None:
        self.calls.clear()

    @abstractmethod
    def run(self, *args, **kwargs):
        ...