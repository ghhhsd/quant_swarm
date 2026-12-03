"""
VaG 门控门面（v4.1：集成经济性硬门）。

关键变更：
1. 新增经济性硬门（成本后 Sharpe / 容量 / 衰减）。
2. 经济性硬门在统计检查之后、边际增益之前。
3. 三道检查变为四道：统计 → 经济性 → 边际 → 叙事。
4. 主干读取经济性判据，不再只进消融比较。
"""
from typing import List, Optional, Callable, Dict, Any
import math
import numpy as np

from quant_swarm.main_tier.l5_vag.oos import walk_forward_split, rolling_oos_sharpes
from quant_swarm.main_tier.l5_vag.statistical import StatisticalChecker
from quant_swarm.main_tier.l5_vag.economic_gate import EconomicGate, EconomicGateResult
from quant_swarm.main_tier.l5_vag.marginal import MarginalGainChecker
from quant_swarm.main_tier.l5_vag.consistency import NarrativeConsistencyChecker
from quant_swarm.main_tier.l5_vag.layered_backtest import LayeredBacktestChecker
from quant_swarm.main_tier.l5_vag.result import GateDecision
from quant_swarm.main_tier.l0_governance import GovernanceLayer
from quant_swarm.main_tier.l1_favor import NarrativeCommitment
from quant_swarm.main_tier.l1_favor.failure import FailureType
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG
from quant_swarm.core import events as flow_events
from quant_swarm.core.judge_lineage import JudgeLineage

from quant_swarm.main_tier.l5_vag.diversity_gate import DiversityGate, DiversityVerdict


class VaGGate:
    def __init__(self, governance: GovernanceLayer,
                 portfolio_sharpe_fn: Callable[[List[str]], float],
                 portfolio_returns_fn: Optional[Callable[[List[str]], np.ndarray]] = None,
                 oos_train_window: int = 500,
                 oos_window: int = 252,
                 oos_step: int = 63,
                 event_log: Optional[EventLog] = None,
                 diversity_gate: Optional[DiversityGate] = None):
        self.gov = governance
        self.portfolio_sharpe_fn = portfolio_sharpe_fn
        self.portfolio_returns_fn = portfolio_returns_fn
        self.oos_train_window = oos_train_window
        self.oos_window = oos_window
        self.oos_step = oos_step
        self.event_log = event_log or GLOBAL_EVENT_LOG
        # v5.x：入库侧防冗余门（子集有效秩 / 共拥挤 / 结构近重复）。
        self.diversity_gate = diversity_gate or DiversityGate(
            event_log=self.event_log,
        )

        self._committed = self.gov.get_committed_thresholds()
        self._th = self._committed.thresholds

        self.statistical = StatisticalChecker(self._th)
        # v4.1 新增：经济性硬门（从 C5.5 提为主干）
        self.economic = EconomicGate(
            min_stress_sharpe=0.0,
            max_capacity_utilization=0.8,
            fdr_alpha=self._th.fdr_alpha,
            event_log=self.event_log,
        )
        self.marginal = MarginalGainChecker(
            threshold=self._th.marginal_gain_threshold,
            weighting="equal",
            fdr_alpha=self._th.marginal_gain_fdr_alpha,
            use_fdr=True,
            event_log=self.event_log,
        )
        self.consistency = NarrativeConsistencyChecker()
        self.layered_backtest = LayeredBacktestChecker()
        # v6.9：裁判血统——把确定性阈值版本写进决策事件，变更即切段。
        self.judge_lineage = JudgeLineage()
        self._n_nominal = 0
        self._effective_n = 0.0

    def evaluate(self,
                 fid: str,
                 net_returns: np.ndarray,
                 factor_returns: np.ndarray,
                 forward_returns: np.ndarray,
                 factor_values: Optional[np.ndarray] = None,
                 fwd_returns: Optional[np.ndarray] = None,
                 batch_id: str = "batch_001",
                 existing_codes: Optional[List[str]] = None,
                 new_code: str = "",
                 narrative_commitment: Optional[NarrativeCommitment] = None,
                 regime_sharpes: Optional[dict] = None,
                 n_obs_per_window: Optional[int] = None,
                 batch_marginal_pvalues: Optional[List[float]] = None,
                 gross_returns: Optional[np.ndarray] = None,
                 positions: Optional[np.ndarray] = None,
                 turnover: Optional[np.ndarray] = None,
                 current_aum: float = 1e8,
                 pool_expressions: Optional[List[str]] = None,
                 pool_returns: Optional[dict] = None,
                 pool_sharpes: Optional[dict] = None) -> GateDecision:
        """
        执行四道检查（v4.1：统计 → 经济性 → 边际 → 叙事）。
        """
        n_nominal = self.gov.get_trial_n(batch_id)
        effective_n = (self.gov.get_effective_trial_n(batch_id)
                       if hasattr(self.gov, "get_effective_trial_n")
                       else float(n_nominal))
        # 高相关变体按 effective N 计；聚类为空时与名义 N 一致。
        n_trials = min(n_nominal, int(math.ceil(float(effective_n)))) \
            if effective_n > 0 else n_nominal
        batch_records = [
            r for r in self.gov.get_batch_records(batch_id)
            if getattr(r, "counted_in_n", True)
        ]
        self._n_nominal = n_nominal
        self._effective_n = float(effective_n)

        # v5.6 冷启动守卫：N=0 时 DSR/FDR 校正无法生效。
        # 不静默放行——写 gate_no_trials 事件，并在最终决策上强制标记人工复核。
        cold_start = n_trials <= 0
        if cold_start:
            self.event_log.append(flow_events.GATE_NO_TRIALS, {
                "fid": fid,
                "batch_id": batch_id,
                "reason": "N=0，多重检验分母为空，DSR/FDR 校正未生效",
                "note": "冷启动首批降级放行，但强制 needs_manual_review=True",
            })

        # 1) 统计检查
        windows = walk_forward_split(
            len(net_returns), self.oos_train_window,
            self.oos_window, self.oos_step,
        )
        oos_sharpes = rolling_oos_sharpes(net_returns, windows)
        n_obs = n_obs_per_window or self.oos_window

        stat_result = self.statistical.check(
            oos_sharpes, n_trials, batch_records, n_obs,
        )
        if stat_result.reasons:
            decision = GateDecision(
                admitted=False, fid=fid,
                failure_stage="statistical",
                failure_type=FailureType.GATE_REJECTED,
                downstream_action="negative_sample",
                reasons=stat_result.reasons,
                statistical=stat_result.to_dict(),
            )
            self._emit_decision(decision, cold_start)
            return decision

        # 1.5) 入库侧防冗余审查（v5.x：子集有效秩 / 共拥挤 / 结构近重复）。
        # 统计显著但高度冗余 / 共拥挤的因子，在此作为入库侧拒绝理由。
        diversity_result = None
        if self.diversity_gate is not None:
            candidate_sharpe = stat_result.mean_oos_sharpe
            diversity_result = self.diversity_gate.check(
                candidate_code=new_code,
                candidate_returns=(
                    np.asarray(net_returns, dtype=float)
                    if net_returns is not None and len(net_returns) > 0
                    else None),
                pool_expressions=pool_expressions,
                pool_returns=pool_returns,
                candidate_sharpe=candidate_sharpe,
                pool_sharpes=pool_sharpes,
            )
            if not diversity_result.ok:
                decision = GateDecision(
                    admitted=False, fid=fid,
                    failure_stage="diversity",
                    failure_type=FailureType.GATE_REJECTED,
                    downstream_action="negative_sample",
                    reasons=[diversity_result.reason],
                    statistical=stat_result.to_dict(),
                )
                self._emit_decision(decision, cold_start)
                return decision

        # 2) 经济性硬门（v4.1 新增）
        economic_result = None
        if (gross_returns is not None
                and positions is not None
                and turnover is not None):
            economic_result = self.economic.evaluate(
                fid=fid,
                gross_returns=gross_returns,
                positions=positions,
                turnover=turnover,
                current_aum=current_aum,
            )
            if not economic_result.passed:
                decision = GateDecision(
                    admitted=False, fid=fid,
                    failure_stage="economic",
                    failure_type=FailureType.GATE_REJECTED,
                    downstream_action="negative_sample",
                    reasons=economic_result.reasons,
                    statistical=stat_result.to_dict(),
                    economic={
                        "stress_100_sharpe": economic_result.stress_100_sharpe,
                        "capacity_tier": economic_result.capacity_tier,
                        "capacity_utilization": economic_result.capacity_utilization,
                        "capacity_weight_multiplier": economic_result.capacity_weight_multiplier,
                    },
                )
                self._emit_decision(decision, cold_start)
                return decision

        # 3) 分层回测
        layered_result = None
        if factor_values is not None and fwd_returns is not None:
            layered_result = self.layered_backtest.check(
                factor_values=factor_values,
                forward_returns=fwd_returns,
            )
            if not layered_result.ok:
                decision = GateDecision(
                    admitted=False, fid=fid,
                    failure_stage="layered_backtest",
                    failure_type=FailureType.GATE_REJECTED,
                    downstream_action="negative_sample",
                    reasons=[layered_result.reason],
                    statistical=stat_result.to_dict(),
                    layered_backtest=layered_result.to_dict(),
                )
                self._emit_decision(decision, cold_start)
                return decision

        # 4) 边际增益
        existing_codes = existing_codes or []
        if self.portfolio_returns_fn is not None:
            # v5.x：边际增益用 NW 检验的 p 值做批次内 BH-FDR 校正。
            # portfolio_returns_fn 提供收益序列 → 算边际增益的 NW p 值；
            # batch_marginal_pvalues 是调用方传入的批次 p 值上下文（可选）。
            current_p = self.marginal.marginal_gain_pvalue(
                self.portfolio_returns_fn, existing_codes, new_code,
            )
            batch_pvalues = list(batch_marginal_pvalues or [])
            current_index = len(batch_pvalues)
            if current_p is not None:
                batch_pvalues.append(current_p)
            marg_result = self.marginal.check(
                existing_codes, new_code, self.portfolio_sharpe_fn,
                batch_marginal_gains=batch_pvalues,
                current_index=current_index,
            )
        else:
            marg_result = self._legacy_marginal_check(
                existing_codes, new_code,
            )

        if not marg_result.passed:
            decision = GateDecision(
                admitted=False, fid=fid,
                failure_stage="marginal",
                failure_type=FailureType.GATE_REJECTED,
                downstream_action="negative_sample",
                reasons=[marg_result.reason],
                statistical=stat_result.to_dict(),
                marginal=marg_result.to_dict(),
                layered_backtest=(layered_result.to_dict()
                                  if layered_result else None),
            )
            self._emit_decision(decision, cold_start)
            return decision

        # 5) 叙事一致性
        cons_result = None
        if narrative_commitment is not None:
            corr = 0.0
            if (len(factor_returns) >= 2
                    and len(forward_returns) == len(factor_returns)
                    and np.std(factor_returns) > 1e-9
                    and np.std(forward_returns) > 1e-9):
                corr = float(np.corrcoef(
                    factor_returns, forward_returns)[0, 1])
            # v5.x 修正：用真实滚动 IC 序列，而非由单点相关系数外推的假序列。
            # 优先用分层回测的滚动 IC；缺失时用 factor_values/fwd_returns
            # 真实计算；再缺失时退化为常数序列（并显式不做衰减判定）。
            ic_series = self._compute_ic_series(
                factor_values, fwd_returns, factor_returns, forward_returns,
            )

            cons_result = self.consistency.check_all(
                narrative_commitment.narrative, corr, ic_series,
                regime_sharpes,
            )
            if not cons_result.consistent:
                decision = GateDecision(
                    admitted=False, fid=fid,
                    failure_stage="narrative",
                    failure_type=FailureType.GATE_REJECTED,
                    downstream_action="mechanism_template",
                    reasons=cons_result.reasons,
                    statistical=stat_result.to_dict(),
                    marginal=marg_result.to_dict(),
                    consistency=cons_result.to_dict(),
                    layered_backtest=(layered_result.to_dict()
                                      if layered_result else None),
                )
                self._emit_decision(decision, cold_start)
                return decision

        decision = GateDecision(
            admitted=True, fid=fid,
            statistical=stat_result.to_dict(),
            marginal=marg_result.to_dict(),
            consistency=(cons_result.to_dict() if cons_result else None),
            layered_backtest=(layered_result.to_dict()
                              if layered_result else None),
            economic=(
                {
                    "stress_100_sharpe": economic_result.stress_100_sharpe,
                    "capacity_tier": economic_result.capacity_tier,
                    "capacity_utilization": economic_result.capacity_utilization,
                    "capacity_weight_multiplier": economic_result.capacity_weight_multiplier,
                } if economic_result else None
            ),
            diversity=(diversity_result.to_dict() if diversity_result else None),
        )
        self._emit_decision(decision, cold_start)
        return decision

    def _emit_decision(self, decision, cold_start: bool) -> None:
        """统一写决策事件：流程事件名 + 内部审计事件，并加盖冷启动标记。

        v6.9：把裁判血统（judge_hash / judge_anchor / judge_segment）写进
        决策事件，使每份评分判定可反推出「用哪一版裁判阈值裁的」。
        """
        decision.cold_start = cold_start
        decision.needs_manual_review = cold_start and decision.admitted
        payload = decision.to_dict()
        payload["n_nominal"] = self._n_nominal
        payload["n_effective"] = self._effective_n
        payload["stage"] = flow_events.GATE_DECISION
        # v6.9：裁判血统。阈值对象即 self._th（FrozenThresholds）。
        self.judge_lineage.observe(self._th, event_log=self.event_log)
        payload["judge_hash"] = self.judge_lineage.judge_hash()
        payload["judge_anchor"] = self.judge_lineage.judge_anchor()
        payload["judge_segment"] = self.judge_lineage.segment()
        self.event_log.append(flow_events.GATE_DECISION, payload)
        self.event_log.append(flow_events.VAG_DECISION, payload)

    def _compute_ic_series(self, factor_values, fwd_returns,
                           factor_returns, forward_returns):
        """真实滚动 IC 序列（替代由单点相关系数外推的假序列）。

        优先级：
        1. factor_values / fwd_returns 的截面滚动 IC（与分层回测同源）；
        2. 退化为单点相关 + 逐步衰减的保守序列（仅当无面板时）。
        返回长度 >= 4 的 ndarray；长度不足时 check_decay 内部会跳过判定。
        """
        if factor_values is not None and fwd_returns is not None:
            try:
                fv = np.asarray(factor_values, dtype=float)
                fr = np.asarray(fwd_returns, dtype=float)
                if fv.ndim == 2 and fr.ndim == 2 and fv.shape == fr.shape:
                    checker = LayeredBacktestChecker()
                    ics = checker._compute_rolling_ic(fv, fr, window=20)
                    if len(ics) >= 4:
                        return np.asarray(ics, dtype=float)
            except Exception:
                pass
        # 无面板回退：用真实单点相关构造保守的单调序列（不再伪造上升）。
        # 该序列仅用于方向判定；衰减类叙事在缺面板时不做严格判定。
        if len(factor_returns) >= 2 and len(forward_returns) == len(factor_returns):
            corr = float(np.corrcoef(factor_returns, forward_returns)[0, 1]) \
                if (np.std(factor_returns) > 1e-9
                    and np.std(forward_returns) > 1e-9) else 0.0
            return np.full(4, corr, dtype=float)
        return np.array([], dtype=float)

    def _legacy_marginal_check(self, existing_codes: List[str],
                               new_code: str):
        from quant_swarm.main_tier.l5_vag.marginal import MarginalResult
        base = self.portfolio_sharpe_fn(existing_codes) if existing_codes else 0.0
        new = self.portfolio_sharpe_fn(existing_codes + [new_code])
        gain = new - base
        passed = gain >= self._th.marginal_gain_threshold
        return MarginalResult(
            base_sharpe=float(base),
            new_sharpe=float(new),
            marginal_gain=float(gain),
            threshold=self._th.marginal_gain_threshold,
            passed=passed,
            reason=("ok" if passed
                    else f"边际增益 {gain:.4f} < {self._th.marginal_gain_threshold}"),
        )