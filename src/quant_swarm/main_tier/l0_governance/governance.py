"""
L0 门面（组合所有子模块）。

组合：
- quota（配额）
- failure_tracker（失败）
- trial_counter（试验 N，委托 core.stats）
- threshold_lifecycle（L0 对 core/threshold_commit 的薄包装）
- difficulty_signal（难度信号）
- invariant（直接使用 core.invariant.InvariantRegistry）
"""
from typing import Optional, Dict, Any

from quant_swarm.main_tier.l0_governance.quota import QuotaManager, RoundQuota, BudgetExceeded
from quant_swarm.main_tier.l0_governance.failure_tracker import FailureTracker, FailurePolicy
from quant_swarm.main_tier.l0_governance.trial_counter import TrialCounter
from quant_swarm.main_tier.l0_governance.threshold_lifecycle import L0ThresholdLifecycle
from quant_swarm.main_tier.l0_governance.difficulty_signal import DifficultySignal, SearchSideAdjustment
from quant_swarm.core.config import GLOBAL_THRESHOLDS, KernelConfig, FrozenThresholds
from quant_swarm.core.stats import SearchBatchCounter
from quant_swarm.core.threshold_commit import ThresholdDerivation, CommittedThreshold
from quant_swarm.core.invariant import InvariantRegistry, InvariantViolation
from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.main_tier.l1_favor.failure import FailureType

from quant_swarm.core.events import FAILURE_RECORDED, QUOTA_RECLAIMED, ROUND_ENDED, ROUND_STARTED

class GovernanceLayer:
    """L0 门面。"""

    def __init__(self,
                 config: KernelConfig = None,
                 thresholds: FrozenThresholds = None,
                 *, event_log: SqliteEventLog):
        self.config = config or KernelConfig()
        self.thresholds = thresholds or GLOBAL_THRESHOLDS
        self.event_log = event_log
        self.quota = QuotaManager(
            token_per_round=self.config.token_budget_per_round,
            compute_per_round=self.config.compute_budget_per_round,
            backtest_per_round=self.config.backtest_budget_per_round,
        )
        self.failures = FailureTracker()
        # v5.6：让试验记账写入本 GovernanceLayer 的事件流，而非全局单例，
        # 否则血统链会断在全局事件日志上，与门控/门控决策事件不同源（现已禁止全局单例）。
        self.trials = TrialCounter(
            counter=SearchBatchCounter(event_log=self.event_log),
            quota=self.quota,
            event_log=self.event_log,
        )
        self.threshold_lifecycle = L0ThresholdLifecycle(self.event_log)
        self.invariants = InvariantRegistry(event_log=self.event_log)
        self.difficulty = DifficultySignal(self.event_log)
        self.round_idx = 0

    # ---- 轮次 + 阈值 commit ---------------------------------------------
    def start_round(self, budget_n: int,
                    triggered_by: str = "l0_start_round",
                    **quota_overrides) -> RoundQuota:
        self.round_idx += 1
        self.failures.reset()
        if not self.threshold_lifecycle.is_committed():
            derivation = ThresholdDerivation(
                budget_n=budget_n,
                acceptable_fdr=self.thresholds.fdr_alpha,
                acceptable_dsr=self.thresholds.dsr_threshold,
                calibration_note=f"round {self.round_idx}",
            )
            self.threshold_lifecycle.commit_for_round(
                round_idx=self.round_idx,
                thresholds=self.thresholds,
                derivation=derivation,
                triggered_by=triggered_by,
            )
        q = self.quota.start_round(**quota_overrides)
        self.event_log.append(ROUND_STARTED, {
            "round_idx": self.round_idx,
            "quota": {"token": q.token_total, "compute": q.compute_total,
                      "backtest": q.backtest_total},
        })
        return q

    def end_round(self) -> None:
        q = self.quota.current
        if q is not None:
            self.event_log.append(ROUND_ENDED, {
                "round_idx": self.round_idx,
                "used": {"token": q.token_used, "compute": q.compute_used,
                         "backtest": q.backtest_used},
            })
        self.quota.end_round()

    # ---- 消耗 -----------------------------------------------------------
    def consume_token(self, n: int) -> None:
        self.quota.consume_token(n)

    def consume_compute(self, sec: float) -> None:
        self.quota.consume_compute(sec)

    def consume_backtest(self, n: int = 1) -> None:
        self.quota.consume_backtest(n)

    # ---- 试验记账 -------------------------------------------------------
    def record_trial(self, batch_id: str, hid: str,
                     net_sharpe: float, n_obs: int,
                     screening_level=None,
                     narrative_hash: str = "", policy_hash: str = "",
                     dedup_skipped: bool = False,
                     consume_backtest: bool = True,
                     provenance: dict = None, mode: str = "production",
                     post_hoc: bool = False,
                     suspected_post_hoc: bool = False,
                     cluster_id: str = ""):
        """记录一次试验（N 口径的唯一入口）。

        screening_level 缺省由 TrialCounter 补为 BACKTESTED（旧调用兼容）。
        """
        from quant_swarm.core.stats import ScreeningLevel
        level = screening_level or ScreeningLevel.BACKTESTED
        return self.trials.record_trial(
            batch_id, hid, net_sharpe, n_obs,
            screening_level=level,
            narrative_hash=narrative_hash, policy_hash=policy_hash,
            dedup_skipped=dedup_skipped,
            consume_backtest=consume_backtest,
            provenance=provenance, mode=mode,
            post_hoc=post_hoc, suspected_post_hoc=suspected_post_hoc,
            cluster_id=cluster_id,
        )

    def get_trial_n(self, batch_id: str) -> int:
        return self.trials.get_n(batch_id)

    def get_effective_trial_n(self, batch_id: str) -> float:
        return self.trials.get_effective_n(batch_id)

    def get_acceptance_trial_n(self, batch_id: str) -> int:
        return self.trials.get_n_acceptance(batch_id)

    def get_batch_records(self, batch_id: str):
        return self.trials.get_records(batch_id)

    def get_batch_sharpes(self, batch_id: str):
        return self.trials.get_sharpes(batch_id)

    # ---- 失败记录 -------------------------------------------------------
    def record_failure(self, hid: str, failure_type: FailureType) -> bool:
        should_prune = self.failures.record(hid, failure_type)
        self.event_log.append(FAILURE_RECORDED, {
            "hid": hid,
            "failure_type": (failure_type.value
                             if hasattr(failure_type, "value")
                             else str(failure_type)),
            "should_prune": should_prune,
        })
        return should_prune

    def is_pruned(self, hid: str) -> bool:
        return self.failures.is_pruned(hid)

    # ---- 动态回收 -------------------------------------------------------
    def reclaim(self, token: int = 0, compute: float = 0.0,
                backtest: int = 0) -> None:
        self.quota.reclaim(token, compute, backtest)
        self.event_log.append(QUOTA_RECLAIMED, {
            "token": token, "compute": compute, "backtest": backtest,
        })

    # ---- 阈值读取 -------------------------------------------------------
    def get_committed_thresholds(self) -> CommittedThreshold:
        return self.threshold_lifecycle.get_committed()

    # ---- 不变核心访问 ---------------------------------------------------
    def get_invariant(self, purpose: str = "",
                      requester: str = "unknown") -> Dict[str, Any]:
        return self.invariants.get(
            log_access=True,
            governance_context={"requester": requester, "purpose": purpose},
        )

    def assert_invariant_unchanged(self, candidate: Dict[str, Any],
                                   requester: str = "unknown") -> None:
        self.invariants.assert_unchanged(
            candidate,
            governance_context={"requester": requester},
        )

    # ---- 难度信号 -------------------------------------------------------
    def evaluate_difficulty(self,
                            recent_growth: list) -> SearchSideAdjustment:
        return self.difficulty.escalate_if_persistent(recent_growth)