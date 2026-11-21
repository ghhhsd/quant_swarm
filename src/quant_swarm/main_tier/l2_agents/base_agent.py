"""Agent 基类（v5.5：统一走 AuditedLLMClient）。

关键变更（v5.5）：
- 移除旧的 LLMClient 同步回退双路径，所有 LLM 调用统一经
  AuditedLLMClient.complete_sync()（指纹 + 快照 + 限流 + 事件 + 缓存）。
- 测试通过 stub_backend 注入桩后端，仍走完整审计链路。
- prompt_hash / output_hash 分别计算（旧版两者相同，溯源失效）。

保留：
1. 每次 LLM 调用前走 governance.consume_token()。
2. 每次调用记录进 self.calls，最终进 L6 事件流。
3. 失败抛 AgentFailure，带 FailureType，供 L1 分流。
4. 输出必须通过 schema 校验。
5. 执行前检查 AGENT_CAPABILITIES，阻断越权调用。
"""
from abc import ABC, abstractmethod
from typing import List, Dict, Any, Optional
import hashlib
import json

from main_tier.l2_agents.llm_client import LLMCallRecord
from main_tier.l2_agents.schema import validate_schema
from main_tier.l1_favor.failure import FailureType
from core.llm import AuditedLLMClient, Priority

# 预算异常：core.llm.errors.BudgetExceeded 与 L0 governance 的同名异常
# 都在此兼容（避免模块级导入 l0_governance 造成的循环导入）。
try:
    from main_tier.l0_governance.quota import BudgetExceeded
except ImportError:  # pragma: no cover
    from core.llm import BudgetExceeded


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

    def __init__(self, llm: AuditedLLMClient, governance,
                 model_hint: Optional[str] = None,
                 learnings_provider=None):
        """llm：统一审计客户端（必传，生产用 create_llm_client 构造）。

        model_hint 仅用于 LLMCallRecord 的模型标签，不参与实际选路——
        真正 provider 由 AuditedLLMClient.default_provider 决定。

        learnings_provider：可选 callable(role) -> List[(pid, content)]，
        由 L7 SkillStateTracker 提供，用于把已晋升的 Learnings 注入 prompt。
        不传则行为与旧版一致（无 learnings 注入）。
        """
        self.llm = llm
        self.gov = governance
        self.model_hint = model_hint or "audited"
        self.calls: List[LLMCallRecord] = []
        self.learnings_provider = learnings_provider

    def _inject_learnings(self, prompt: str) -> str:
        """把 L7 已晋升 Learnings 拼到 prompt 头部（影子副本由 provider 过滤）。"""
        if self.learnings_provider is None:
            return prompt
        try:
            pairs = self.learnings_provider(self.role) or []
        except Exception:
            return prompt
        if not pairs:
            return prompt
        block = "\n".join(f"- [{pid}] {content}" for pid, content in pairs)
        return f"## 已验证的研究经验（Learnings）\n{block}\n\n{prompt}"

    def _check_capability(self, capability: str) -> None:
        """执行前检查能力矩阵（硬约束）。"""
        try:
            from core.config import AGENT_CAPABILITIES
        except ImportError:
            # 配置不可用是基础设施故障，不应静默放行越权调用。
            raise AgentFailure(
                FailureType.LOGIC, "能力矩阵不可加载，拒绝执行")
        caps = AGENT_CAPABILITIES.get(self.role, set())
        if capability not in caps:
            raise AgentFailure(
                FailureType.LOGIC,
                f"Agent {self.role} 不具备 {capability} 能力（越权调用）",
            )

    def _call_llm(self, prompt: str, *, temperature: Optional[float] = None,
                  seed: Optional[int] = None) -> LLMCallRecord:
        self._check_capability("llm_call")

        temp = temperature if temperature is not None else self.default_temperature
        estimated_tokens = max(1, len(prompt) // 2 + self.max_tokens)
        try:
            self.gov.consume_token(estimated_tokens)
        except BudgetExceeded as e:
            raise AgentFailure(FailureType.DATA, f"Token 配额不足: {e}")

        trace_id = f"{self.role}-{seed if seed is not None else 'na'}"
        final_prompt = self._inject_learnings(prompt)
        try:
            resp = self.llm.complete_sync(
                messages=[{"role": "user", "content": final_prompt}],
                temperature=temp,
                max_tokens=self.max_tokens,
                trace_id=trace_id,
                priority=Priority.ANALYST,
                role=self.role,
            )
        except Exception as e:
            raise AgentFailure(FailureType.LOGIC, f"LLM 调用失败: {e}")

        if not resp.ok:
            raise AgentFailure(
                FailureType.LOGIC, f"LLM 调用失败: {resp.error}")

        record = LLMCallRecord(
            agent_role=self.role,
            model=self.model_hint,
            temperature=temp,
            prompt=final_prompt,
            output=resp.output,
            tokens_in=estimated_tokens,
            tokens_out=max(1, len(resp.output) // 4),
            seed=seed,
        )
        self.calls.append(record)

        # 轨迹记录（prompt_hash / output_hash 分别计算，关联权威事件）
        try:
            self.gov.event_log.append("agent_trace", {
                "agent_role": self.role,
                "prompt_hash": hashlib.sha256(prompt.encode()).hexdigest()[:16],
                "output_hash": (
                    hashlib.sha256(resp.output.encode()).hexdigest()[:16]),
                "tokens": record.tokens_in + record.tokens_out,
                "temperature": temp,
                "llm_snapshot_ref": resp.snapshot_ref,
                "llm_fingerprint": resp.fingerprint,
            })
        except Exception:
            pass

        return record

    @staticmethod
    def _parse_json_output(output: str, schema: dict,
                           inject: Optional[Dict[str, Any]] = None
                           ) -> Dict[str, Any]:
        """解析并校验 LLM 输出。

        inject：由代码注入、无需 LLM 生成的字段（如 analyst/round_idx）。
        必须在 schema 校验前合入，否则 required 检查会误判失败。
        """
        try:
            obj = json.loads(output)
        except json.JSONDecodeError as e:
            raise AgentFailure(FailureType.SYNTAX, f"LLM 输出非合法 JSON: {e}")
        if inject:
            obj.update(inject)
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
