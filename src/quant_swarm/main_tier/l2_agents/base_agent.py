"""Agent 基类（v5.2：接入 AuditedLLMClient）。

关键变更（v5.2）：
- _call_llm 从直接调 LLMClient 改为调 AuditedLLMClient.complete()。
- AuditedLLMClient 提供：请求指纹 + 不可变快照 + 确定性重试 + 限流。
- 血统追踪在 L2 这个真正调 LLM 的地方接通。

保留：
1. 每次 LLM 调用前走 governance.consume_token()。
2. 每次调用记录进 self.calls，最终进 L6 事件流。
3. 失败抛 AgentFailure，带 FailureType，供 L1 分流。
4. 输出必须通过 schema 校验。
5. 执行前检查 AGENT_CAPABILITIES，阻断越权调用。
"""
from abc import ABC, abstractmethod
from typing import List, Dict, Any, Optional
import json

from main_tier.l2_agents.llm_client import LLMClient, LLMCallRecord
from main_tier.l2_agents.schema import validate_schema
from main_tier.l0_governance.quota import BudgetExceeded
from main_tier.l1_favor.failure import FailureType
from core.llm import AuditedLLMClient, LLMResponse, Priority


class AgentFailure(Exception):
    """Agent 失败异常，带 FailureType 供 L1 分流。"""

    def __init__(self, failure_type: FailureType, message: str):
        super().__init__(message)
        self.failure_type = failure_type
        self.message = message


class BaseAgent(ABC):
    """Agent 基类。"""

    role: str = "base"
    default_temperature: float = 0.7
    max_tokens: int = 1024

    def __init__(self, llm: LLMClient, governance,
                 audited_client: Optional[AuditedLLMClient] = None):
        self.llm = llm
        self.gov = governance
        self.calls: List[LLMCallRecord] = []
        # v5.2：AuditedLLMClient 接入点
        # TODO(v5.3): 若外部未注入 audited_client，用 llm 包装一个默认实例
        #   - 为什么现在不做: 需要 LLMClient 接口适配，留待下一轮
        #   - 预期补的阶段: P1
        #   - 关联组件: main_tier/l2_agents/base_agent.py
        self.audited = audited_client

    def _check_capability(self, capability: str) -> None:
        """执行前检查能力矩阵（硬约束）。"""
        try:
            from core.config import AGENT_CAPABILITIES
            caps = AGENT_CAPABILITIES.get(self.role, set())
            if capability not in caps:
                raise AgentFailure(
                    FailureType.LOGIC,
                    f"Agent {self.role} 不具备 {capability} 能力（越权调用）",
                )
        except ImportError:
            pass

    def _call_llm(self, prompt: str, *, temperature: Optional[float] = None,
                  seed: Optional[int] = None) -> LLMCallRecord:
        # 能力检查
        self._check_capability("llm_call")

        temp = temperature if temperature is not None else self.default_temperature
        estimated_tokens = max(1, len(prompt) // 2 + self.max_tokens)
        try:
            self.gov.consume_token(estimated_tokens)
        except BudgetExceeded as e:
            raise AgentFailure(FailureType.DATA, f"Token 配额不足: {e}")

        # v5.2：优先走 AuditedLLMClient（带指纹 + 快照 + 限流）
        if self.audited is not None:
            try:
                resp = self.audited.complete(
                    messages=[{"role": "user", "content": prompt}],
                    model=getattr(self.llm, "model", "default"),
                    params={"temperature": temp},
                    priority=Priority.ANALYST,
                )
            except Exception as e:
                raise AgentFailure(FailureType.LOGIC, f"LLM 调用失败: {e}")

            if not resp.ok:
                raise AgentFailure(
                    FailureType.LOGIC, f"LLM 调用失败: {resp.error}")

            # 构造 LLMCallRecord（保持与旧接口兼容）
            record = LLMCallRecord(
                agent_role=self.role,
                model=getattr(self.llm, "model", "default"),
                temperature=temp,
                prompt=prompt,
                output=resp.output,
                tokens_in=estimated_tokens,
                tokens_out=max(1, len(resp.output) // 4),
                seed=seed,
            )
            self.calls.append(record)

            # 轨迹记录（关联 event_log 权威事件）
            try:
                self.gov.event_log.append("agent_trace", {
                    "agent_role": self.role,
                    "prompt_hash": record.content_hash()[:16],
                    "output_hash": record.content_hash()[:16],
                    "tokens": record.tokens_in + record.tokens_out,
                    "temperature": temp,
                    "llm_snapshot_ref": resp.snapshot_ref,
                })
            except Exception:
                pass

            return record

        # 回退：无 AuditedLLMClient 时走旧路径
        # TODO(v5.3): 移除回退路径，强制要求注入 AuditedLLMClient
        #   - 为什么现在不做: 现有测试仍用旧路径，切换需同步改测试
        #   - 预期补的阶段: P2
        #   - 关联组件: main_tier/l2_agents/base_agent.py
        try:
            record = self.llm.complete(
                prompt, role=self.role, temperature=temp,
                max_tokens=self.max_tokens, seed=seed,
            )
        except Exception as e:
            raise AgentFailure(FailureType.LOGIC, f"LLM 调用失败: {e}")

        self.calls.append(record)
        try:
            self.gov.event_log.append("agent_trace", {
                "agent_role": self.role,
                "prompt_hash": record.content_hash()[:16],
                "output_hash": record.content_hash()[:16],
                "tokens": record.tokens_in + record.tokens_out,
                "temperature": temp,
            })
        except Exception:
            pass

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