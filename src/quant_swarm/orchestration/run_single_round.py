"""
单轮因子发掘完整流程（v3.5：集成特征 + 分层回测 + 组合约束）。

流程：
1. L1 叙事预承诺
2. L2 多 Agent 编码
3. L1 完整校验
4. L4 DSL 三层检查
5. 回测（成本后 Sharpe）
6. L0 记账 N
7. L5 门控（统计 + 分层回测 + 边际 + 叙事）
8. L3 入精英池
"""
from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any, Callable
import time

import numpy as np

from core.config import GLOBAL_KERNEL, GLOBAL_THRESHOLDS
from core.data import SyntheticDataGenerator, SyntheticDataConfig
from core.backtest import PanelBuilder, BatchBacktester
from core.portfolio import PortfolioConfig, PortfolioBuilder
from core.event_log import EventLog, GLOBAL_EVENT_LOG
from core.features import FeatureBuilder, FeaturePanel

from main_tier.l0_governance import GovernanceLayer
from main_tier.l1_favor import (
    NarrativeGate, FactorGate, FavorResult,
    Narrative, Direction, DecayPattern,
)
from main_tier.l1_favor.failure import FailureType
from main_tier.l2_agents import (
    MultiAgentNetwork, StubLLMClient, AgentFailure,
)
from main_tier.l3_evolution import EvolutionEngine, Factor
from main_tier.l4_sandbox import SandboxLayer
from main_tier.l5_vag import VaGGate


@dataclass
class SingleRoundResult:
    """单轮结果。"""
    success: bool
    stage: str
    hid: str
    narrative: Optional[Narrative] = None
    narrative_commitment: Optional[Any] = None
    network_result: Optional[Any] = None
    code: Optional[str] = None
    check_result: Optional[Any] = None
    bt_result: Optional[Any] = None
    gate_decision: Optional[Any] = None
    factor: Optional[Factor] = None
    failure_type: Optional[FailureType] = None
    reason: Optional[str] = None
    elapsed_s: float = 0.0
    engine_stats: Optional[Dict] = None

    def summary(self) -> str:
        lines = [f"=== 单轮结果: {self.hid} ==="]
        lines.append(f"成功: {self.success}")
        lines.append(f"阶段: {self.stage}")
        if self.code:
            lines.append(f"表达式: {self.code}")
        if self.bt_result:
            lines.append(f"净 Sharpe (stress_100): {self.bt_result.net_sharpe:.3f}")
        if self.gate_decision:
            lines.append(f"门控: {'通过' if self.gate_decision.admitted else '拒绝'}")
            if not self.gate_decision.admitted:
                lines.append(f"  失败阶段: {self.gate_decision.failure_stage}")
                lines.append(f"  回灌目标: {self.gate_decision.downstream_action}")
        if self.factor:
            lines.append(f"入池: sharpe={self.factor.sharpe:.3f}, "
                         f"gain={self.factor.marginal_gain:.3f}")
        lines.append(f"耗时: {self.elapsed_s:.2f}s")
        return "\n".join(lines)


def default_narrative_factory(hid: Optional[str] = None) -> Narrative:
    if hid is None:
        hid = f"h_{int(time.time() * 1000) % 100000:05d}"
    return Narrative(
        hid=hid, mechanism_family="momentum",
        direction=Direction.LONG,
        conditions=["高流动性市场", "非极端波动"],
        decay=DecayPattern.PERSISTENT,
        economic_logic="动量延续效应：过去赢家继续跑赢",
        falsifiable_statement="若 OOS IC 不显著为正，则假设被证伪",
    )


def run_single_round(
        narrative_factory: Callable[[], Narrative] = default_narrative_factory,
        panel=None,
        feature_panel: Optional[FeaturePanel] = None,
        gov=None,
        engine=None,
        event_log=None,
        batch_id: str = "batch_001",
        budget_n: int = 20,
        verbose: bool = True,
) -> SingleRoundResult:
    """单轮因子发掘完整流程。"""
    start_time = time.time()
    log = event_log or GLOBAL_EVENT_LOG

    # 0. 环境准备
    if panel is None:
        data_config = SyntheticDataConfig(n_days=1200, n_assets=50, seed=42)
        df = SyntheticDataGenerator(data_config).generate()
        panel = PanelBuilder().build(df)

    # 【v3.5】构造特征面板
    if feature_panel is None:
        feature_builder = FeatureBuilder(panel)
        feature_panel = feature_builder.build_all()

    if gov is None:
        gov = GovernanceLayer(GLOBAL_KERNEL, GLOBAL_THRESHOLDS, event_log=log)
        gov.start_round(budget_n=budget_n, triggered_by="run_single_round")

    if engine is None:
        engine = EvolutionEngine(event_log=log)

    # 1. 生成叙事
    narrative = narrative_factory()
    hid = narrative.hid

    # 2. L1 叙事门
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

    # 3. L2 编码
    network = MultiAgentNetwork(
        governance=gov,
        analyst_llm=StubLLMClient("analyst", seed=1),
        debate_llm=StubLLMClient("debate", seed=2),
        codegen_llm=StubLLMClient("codegen", seed=3),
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

    # 4. L1 因子门
    factor_gate = FactorGate(
        StubLLMClient("validator", seed=99), gov,
        codegen_llm=StubLLMClient("codegen", seed=1), event_log=log,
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

    # 5. L4 DSL 检查
    sandbox = SandboxLayer()
    check = sandbox.check(code)
    if not check.ok:
        gov.record_failure(hid, check.failure_type)
        return SingleRoundResult(
            success=False, stage="l4_dsl", hid=hid,
            narrative=narrative, narrative_commitment=commitment,
            network_result=network_result, code=code,
            check_result=check,
            failure_type=check.failure_type,
            reason=f"[{check.stage}] {check.reason}",
            elapsed_s=time.time() - start_time,
        )

    # 6. 回测
    try:
        backtester = BatchBacktester(panel, cost_scenario="stress_100")
        bt_results = backtester.backtest([code], fids=[hid])
        bt_result = bt_results.results[0]
    except Exception as e:
        return SingleRoundResult(
            success=False, stage="l4_dsl", hid=hid,
            narrative=narrative, narrative_commitment=commitment,
            network_result=network_result, code=code,
            check_result=check,
            failure_type=FailureType.BACKTEST,
            reason=f"回测异常: {e}",
            elapsed_s=time.time() - start_time,
        )

    # 7. L0 记账 N
    try:
        gov.record_trial(
            batch_id=batch_id, hid=hid,
            net_sharpe=bt_result.net_sharpe, n_obs=bt_result.n_obs,
        )
    except Exception as e:
        return SingleRoundResult(
            success=False, stage="budget_exceeded", hid=hid,
            narrative=narrative, narrative_commitment=commitment,
            network_result=network_result, code=code,
            check_result=check, bt_result=bt_result,
            failure_type=FailureType.GATE_REJECTED,
            reason=f"记账失败: {e}",
            elapsed_s=time.time() - start_time,
        )

    # 8. L5 门控（含分层回测）
    def portfolio_sharpe_fn(codes: List[str]) -> float:
        if not codes:
            return 0.0
        cfg = PortfolioConfig(weighting="equal", cost_scenario="stress_100")
        builder = PortfolioBuilder(panel, cfg)
        return builder.build(codes).net_sharpe

    gate = VaGGate(gov, portfolio_sharpe_fn, event_log=log)
    existing_codes = [f.code for f in engine.pool.all_factors()]

    # 构造 forward_returns（简化：用因子值作为 forward 的代理）
    factor_values = bt_result.factor_values
    forward_returns = np.nan_to_num(factor_values, nan=0.0)

    try:
        decision = gate.evaluate(
            fid=hid,
            net_returns=bt_result.net_returns,
            factor_returns=bt_result.gross_returns,
            forward_returns=bt_result.gross_returns,
            factor_values=factor_values,        # v3.5 新增
            fwd_returns=forward_returns,        # v3.5 新增
            batch_id=batch_id,
            existing_codes=existing_codes,
            new_code=code,
            narrative_commitment=commitment,
        )
    except Exception as e:
        return SingleRoundResult(
            success=False, stage="l5_gate", hid=hid,
            narrative=narrative, narrative_commitment=commitment,
            network_result=network_result, code=code,
            check_result=check, bt_result=bt_result,
            failure_type=FailureType.GATE_REJECTED,
            reason=f"门控异常: {e}",
            elapsed_s=time.time() - start_time,
        )

    if not decision.admitted:
        if decision.downstream_action == "negative_sample":
            gov.record_failure(hid, FailureType.GATE_REJECTED)
        return SingleRoundResult(
            success=False, stage="l5_gate", hid=hid,
            narrative=narrative, narrative_commitment=commitment,
            network_result=network_result, code=code,
            check_result=check, bt_result=bt_result,
            gate_decision=decision,
            failure_type=FailureType.GATE_REJECTED,
            reason=f"门控拒绝 ({decision.failure_stage})",
            elapsed_s=time.time() - start_time,
        )

    # 9. L3 入池
    marginal_gain = (decision.marginal["marginal_gain"]
                     if decision.marginal else 0.0)
    factor = Factor(
        fid=hid, family=narrative.mechanism_family,
        code=code, ast_depth=check.max_depth,
        sharpe=bt_result.net_sharpe, marginal_gain=marginal_gain,
    )

    try:
        engine.tree.add(factor)
    except ValueError as e:
        return SingleRoundResult(
            success=False, stage="l3_rejected", hid=hid,
            narrative=narrative, narrative_commitment=commitment,
            network_result=network_result, code=code,
            check_result=check, bt_result=bt_result,
            gate_decision=decision, factor=factor,
            reason=f"树添加失败: {e}",
            elapsed_s=time.time() - start_time,
        )

    admitted = engine.admit(
        factor, panel=panel,
        factor_returns=bt_result.net_returns,
        check_crowding=True,
    )

    elapsed = time.time() - start_time
    return SingleRoundResult(
        success=admitted,
        stage="l3_admitted" if admitted else "l3_rejected",
        hid=hid,
        narrative=narrative, narrative_commitment=commitment,
        network_result=network_result, code=code,
        check_result=check, bt_result=bt_result,
        gate_decision=decision, factor=factor,
        elapsed_s=elapsed, engine_stats=engine.stats(),
    )


if __name__ == "__main__":
    result = run_single_round(verbose=True)
    print(result.summary())