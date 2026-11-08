# ==========================================================
# 2. L1 叙事门（不依赖 code）
# ==========================================================
from main_tier.l1_favor import NarrativeGate

narrative_gate = NarrativeGate(log)
ng_result = narrative_gate.commit(narrative)
if not ng_result.passed:
    return SingleRoundResult(
        success=False, stage="l1_narrative", hid=hid,
        narrative=narrative,
        failure_type=ng_result.failure_type,
        reason=ng_result.failure_trace.message,
        elapsed_s=time.time() - start_time,
    )

commitment = ng_result.commitment
if verbose:
    print(f"[2] 叙事预承诺: hash={commitment.hash[:12]}...")

# ==========================================================
# 3. L2 多 Agent 编码（只依赖 narrative + commitment）
# ==========================================================
analyst_llm = StubLLMClient("analyst", seed=1)
debate_llm = StubLLMClient("debate", seed=2)
codegen_llm = StubLLMClient("codegen", seed=3)
validator_llm = StubLLMClient("validator", seed=99)

network = MultiAgentNetwork(
    governance=gov,
    analyst_llm=analyst_llm,
    debate_llm=debate_llm,
    codegen_llm=codegen_llm,
    max_debate_rounds=3,
    convergence_threshold=0.15,
)

try:
    network_result = network.run(narrative, commitment)
except AgentFailure as e:
    gov.record_failure(hid, e.failure_type)
    return SingleRoundResult(
        success=False, stage="l2_codegen", hid=hid,
        narrative=narrative, narrative_commitment=commitment,
        failure_type=e.failure_type, reason=e.message,
        elapsed_s=time.time() - start_time,
    )

code = network_result.codegen.expression
if verbose:
    print(f"[3] L2 编码: {code}")
    print(f"    辩论轮数: {network_result.debate.n_rounds}, "
          f"分歧度: {network_result.debate.final_divergence:.2f}")

# ==========================================================
# 4. L1 因子门（依赖 code）
# ==========================================================
from main_tier.l1_favor import FactorGate

factor_gate = FactorGate(
    validator_llm, gov, codegen_llm=codegen_llm, event_log=log,
)
favor_result = factor_gate.validate(narrative, commitment, code)
if not favor_result.passed:
    gov.record_failure(hid, favor_result.failure_type)
    return SingleRoundResult(
        success=False, stage="l1_validate", hid=hid,
        narrative=narrative, narrative_commitment=commitment,
        network_result=network_result, code=code,
        failure_type=favor_result.failure_type,
        reason=favor_result.failure_trace.message,
        elapsed_s=time.time() - start_time,
    )

if verbose:
    print(f"[4] L1 校验通过: 事实 {len(favor_result.fact_results)} 项 "
          f"+ LLM 三阶段")