"""
因子门（v3.2 拆门 + v3.3 因果隔离 + v3.7 符号方向一致性 + v6.11 语义探针归位）。

关键设计：
1. 非 LLM 事实校验（数据可观测性 / 经济先验 / 机制对齐）—— 确定性裁判，最终 gate。
2. 异构 LLM 校验（三阶段拆解）—— v6.11 起降为「旁路证据」，不驱动 gate。
3. 组合判定：最终通过与否由确定性事实校验 + 因果隔离 + 符号方向一致性决定，
   异构 LLM 校验的结论只作旁路证据记录进事件流（对齐微软白皮书：LLM 只产
   证据，分数在模型外由确定性规则算）。
4. v3.3：因果隔离检查（独立 LLM 反向生成测试）。
5. v3.7：符号方向一致性检查（借鉴 QuantaAlpha）。

符号方向一致性：
- 叙事说 LONG 的因子，表达式实际应做多（因子值与 forward_returns 正相关）。
- 叙事说 SHORT 的因子，表达式实际应做空（因子值与 forward_returns 负相关）。
- 检查方式：用因子值与 forward_returns 的截面相关符号判定。
- 不一致 → FailureType.LOGIC。
"""
from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any
import numpy as np

from quant_swarm.main_tier.l1_favor.narrative import (
    Narrative, NarrativeCommitment, Direction,
)
from quant_swarm.main_tier.l1_favor.facts import FactChecker, FactCheckResult
from quant_swarm.main_tier.l1_favor.semantic_probe import (
    SemanticProbe, SemanticProbeVerdict,
)
from quant_swarm.main_tier.l1_favor.failure import FailureType, FailureTrace
from quant_swarm.main_tier.l0_governance import GovernanceLayer
from quant_swarm.core.llm import AuditedLLMClient, Priority
from quant_swarm.main_tier.l2_agents.llm_client import as_audited_client
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import FACTOR_GATE_FAILED, FACTOR_GATE_PASSED, SEMANTIC_PROBE_ERROR, SEMANTIC_PROBE_VERDICT

@dataclass
class CausalIsolationResult:
    """因果隔离结果。"""
    ok: bool
    reverse_narrative: Optional[str] = None
    similarity: float = 0.0
    reason: Optional[str] = None


@dataclass
class DirectionConsistencyResult:
    """符号方向一致性结果（v3.7 新增）。"""
    ok: bool
    narrative_direction: str
    actual_correlation: float
    reason: Optional[str] = None


@dataclass
class FavorResult:
    """因子门结果。"""
    passed: bool
    hid: str
    narrative: Optional[Narrative] = None
    narrative_commitment: Optional[NarrativeCommitment] = None
    code: Optional[str] = None
    failure_type: Optional[FailureType] = None
    failure_trace: Optional[FailureTrace] = None
    fact_results: List[FactCheckResult] = field(default_factory=list)
    semantic_probe_verdict: Optional[SemanticProbeVerdict] = None
    causal_isolation: Optional[CausalIsolationResult] = None
    direction_consistency: Optional[DirectionConsistencyResult] = None

    @property
    def narrative_hash(self) -> Optional[str]:
        return (self.narrative_commitment.hash
                if self.narrative_commitment else None)


class FactorGate:
    """因子门。"""

    def __init__(self,
                 semantic_probe_llm: AuditedLLMClient,
                 governance: GovernanceLayer,
                 causal_isolation_llm: Optional[AuditedLLMClient] = None,
                 codegen_llm: Optional[AuditedLLMClient] = None,
                 event_log: Optional[EventLog] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        # 兼容旧调用方传入 StubLLMClient：统一包装为审计客户端
        semantic_probe_llm = as_audited_client(semantic_probe_llm, self.event_log)
        codegen_llm = (as_audited_client(codegen_llm, self.event_log)
                       if codegen_llm is not None else None)
        causal_isolation_llm = (
            as_audited_client(causal_isolation_llm, self.event_log)
            if causal_isolation_llm is not None else semantic_probe_llm
        )
        self.fact_checker = FactChecker()
        self.semantic_probe = SemanticProbe(
            semantic_probe_llm, governance, codegen_llm=codegen_llm,
        )
        self.causal_isolation_llm = causal_isolation_llm

    def validate(self,
                 narrative: Narrative,
                 commitment: NarrativeCommitment,
                 code: str,
                 factor_values: Optional[np.ndarray] = None,
                 forward_returns: Optional[np.ndarray] = None) -> FavorResult:
        """
        因子校验。

        v3.7 新增参数：
        - factor_values：(T, A) 因子值，用于符号方向一致性检查
        - forward_returns：(T, A) 下期收益
        """
        hid = narrative.hid

        # 0) 前置条件校验
        if commitment is None:
            return self._fail(
                hid, FailureType.LOGIC, "precondition",
                "commitment 为空（必须先用 NarrativeGate.commit）",
                narrative=narrative,
            )
        if commitment.narrative.hid != hid:
            return self._fail(
                hid, FailureType.LOGIC, "precondition",
                f"commitment.hid ({commitment.narrative.hid}) "
                f"!= narrative.hid ({hid})",
                narrative=narrative, commitment=commitment,
            )

        # 1) 非 LLM 事实校验
        fact_results = self.fact_checker.check_all(narrative, code)
        for r in fact_results:
            if not r.ok:
                ftype = (FailureType.DATA
                         if r.constraint == "data_observability"
                         else FailureType.LOGIC)
                return self._fail(
                    hid, ftype, "fact_check", r.reason,
                    narrative, commitment, code, fact_results,
                )

        # 2) 异构 LLM 校验 —— v6.11 归位为「旁路证据」，不再一票否决。
        # 语义探针（semantic_probe）只产出结构化观察，最终 gate 由 facts.py
        # 确定性校验 + 统计门/回测决定（对齐微软白皮书：LLM 只产证据，分数
        # 在模型外由确定性规则算）。
        verdict = None
        try:
            verdict = self.semantic_probe.run(narrative, code)
        except Exception as e:
            # 探针失败不阻断 gate，只留痕（旁路证据缺失本身是信息）。
            self.event_log.append(SEMANTIC_PROBE_ERROR, {
                "hid": hid,
                "narrative_hash": commitment.hash,
                "error": str(e),
            })

        # 旁路证据落事件流（无论 pass/fail/error，都只记录、不 gate）。
        self.event_log.append(SEMANTIC_PROBE_VERDICT, {
            "hid": hid,
            "narrative_hash": commitment.hash,
            "llm_pass": verdict.llm_pass if verdict else None,
            "mechanism_valid": (
                verdict.mechanism_valid if verdict else None),
            "data_observable": (
                verdict.data_observable if verdict else None),
            "counterexamples": (
                verdict.counterexamples if verdict else []),
            "reason": verdict.reason if verdict else "",
            "note": "旁路证据：LLM 校验结论不驱动 gate，仅供后续统计门/回测参考",
        })

        # 3) 因果隔离检查（v3.3）
        isolation = self._check_causal_isolation(narrative, code)
        if not isolation.ok:
            return self._fail(
                hid, FailureType.LOGIC, "causal_isolation",
                f"代码与叙事存在强条件依赖: {isolation.reason}",
                narrative, commitment, code, fact_results, verdict,
                causal_isolation=isolation,
            )

        # 4) 符号方向一致性检查（v3.7 新增）
        direction_result = None
        if factor_values is not None and forward_returns is not None:
            direction_result = self._check_direction_consistency(
                narrative, factor_values, forward_returns,
            )
            if not direction_result.ok:
                return self._fail(
                    hid, FailureType.LOGIC, "direction_consistency",
                    direction_result.reason,
                    narrative, commitment, code, fact_results, verdict,
                    causal_isolation=isolation,
                    direction_consistency=direction_result,
                )

        self.event_log.append(FACTOR_GATE_PASSED, {
            "hid": hid,
            "narrative_hash": commitment.hash,
            "causal_isolation_similarity": isolation.similarity,
            "direction_consistency_corr": (
                direction_result.actual_correlation
                if direction_result else None
            ),
        })
        return FavorResult(
            passed=True,
            hid=hid,
            narrative=narrative,
            narrative_commitment=commitment,
            code=code,
            fact_results=fact_results,
            semantic_probe_verdict=verdict,
            causal_isolation=isolation,
            direction_consistency=direction_result,
        )

    def _check_causal_isolation(self, narrative: Narrative,
                                code: str) -> CausalIsolationResult:
        """因果隔离检查：用独立 LLM 反向生成测试。"""
        prompt = (
            f"请根据以下因子表达式，反推它背后的经济学机制（一句话）：\n"
            f"{code}\n"
            f"只输出机制描述，不要解释。"
        )
        try:
            resp = self.causal_isolation_llm.complete_sync(
                messages=[{"role": "user", "content": prompt}],
                temperature=0.9,
                trace_id="causal_isolation",
                priority=Priority.EXPLORATION,
            )
            if not resp.ok:
                raise RuntimeError(f"因果隔离 LLM 调用失败: {resp.error}")
            reverse_narrative = resp.output.strip()
        except Exception as e:
            return CausalIsolationResult(
                ok=True,
                reason=f"因果隔离检查失败: {e}",
            )

        original_tokens = set(narrative.economic_logic.lower().split())
        reverse_tokens = set(reverse_narrative.lower().split())
        if not original_tokens or not reverse_tokens:
            similarity = 0.0
        else:
            similarity = len(original_tokens & reverse_tokens) / len(
                original_tokens | reverse_tokens)

        threshold = 0.7
        if similarity > threshold:
            return CausalIsolationResult(
                ok=False,
                reverse_narrative=reverse_narrative,
                similarity=similarity,
                reason=f"反向生成叙事与原始叙事相似度 {similarity:.2f} "
                       f"> {threshold}",
            )

        return CausalIsolationResult(
            ok=True,
            reverse_narrative=reverse_narrative,
            similarity=similarity,
        )

    def _check_direction_consistency(
            self,
            narrative: Narrative,
            factor_values: np.ndarray,
            forward_returns: np.ndarray,
    ) -> DirectionConsistencyResult:
        """
        符号方向一致性检查（v3.7）。

        用因子值与 forward_returns 的截面相关符号判定实际方向：
        - 若叙事说 LONG（期望因子值高 → 未来收益高），
          实际相关应 > 0。
        - 若叙事说 SHORT（期望因子值高 → 未来收益低），
          实际相关应 < 0。
        - NEUTRAL 无约束。
        """
        # 计算截面相关（去掉 NaN）
        correlations = []
        T, A = factor_values.shape
        for t in range(T - 1):
            fv_row = factor_values[t]
            fr_row = forward_returns[t + 1]
            valid = ~np.isnan(fv_row) & ~np.isnan(fr_row)
            if valid.sum() < 10:
                continue
            if np.std(fv_row[valid]) < 1e-9:
                continue
            corr = np.corrcoef(fv_row[valid], fr_row[valid])[0, 1]
            if not np.isnan(corr):
                correlations.append(corr)

        if not correlations:
            # 无有效相关，不阻断（保守）
            return DirectionConsistencyResult(
                ok=True,
                narrative_direction=narrative.direction.value,
                actual_correlation=0.0,
                reason="无有效相关，跳过检查",
            )

        mean_corr = float(np.mean(correlations))

        # 判定
        if narrative.direction == Direction.LONG:
            if mean_corr <= 0:
                return DirectionConsistencyResult(
                    ok=False,
                    narrative_direction="long",
                    actual_correlation=mean_corr,
                    reason=f"叙事说 LONG，但实际截面相关 {mean_corr:.3f} <= 0",
                )
        elif narrative.direction == Direction.SHORT:
            if mean_corr >= 0:
                return DirectionConsistencyResult(
                    ok=False,
                    narrative_direction="short",
                    actual_correlation=mean_corr,
                    reason=f"叙事说 SHORT，但实际截面相关 {mean_corr:.3f} >= 0",
                )
        # NEUTRAL 无约束

        return DirectionConsistencyResult(
            ok=True,
            narrative_direction=narrative.direction.value,
            actual_correlation=mean_corr,
        )

    def _fail(self, hid: str, failure_type: FailureType,
              stage: str, message: str,
              narrative=None, commitment=None, code=None,
              fact_results=None, verdict=None,
              causal_isolation=None,
              direction_consistency=None) -> FavorResult:
        trace = FailureTrace(
            hid=hid, failure_type=failure_type, stage=stage,
            message=message,
            context={"narrative_hash": (commitment.hash
                                        if commitment else None)},
        )
        self.event_log.append(FACTOR_GATE_FAILED, trace.to_dict())
        return FavorResult(
            passed=False, hid=hid,
            narrative=narrative,
            narrative_commitment=commitment,
            code=code,
            failure_type=failure_type,
            failure_trace=trace,
            fact_results=fact_results or [],
            semantic_probe_verdict=verdict,
            causal_isolation=causal_isolation,
            direction_consistency=direction_consistency,
        )