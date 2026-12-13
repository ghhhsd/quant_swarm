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

from quant_panel import ResearchMode, ResearchModeViolation

from quant_swarm.main_tier.l0_governance.quota import QuotaManager, RoundQuota, BudgetExceeded
from quant_swarm.main_tier.l0_governance.failure_tracker import FailureTracker, FailurePolicy
from quant_swarm.main_tier.l0_governance.trial_counter import TrialCounter
from quant_swarm.main_tier.l0_governance.threshold_lifecycle import L0ThresholdLifecycle
from quant_swarm.main_tier.l0_governance.difficulty_signal import DifficultySignal, SearchSideAdjustment
from quant_swarm.core.config import GLOBAL_THRESHOLDS, KernelConfig, FrozenThresholds
from quant_swarm.core.research_mode import trial_mode_for
from quant_swarm.core.stats import SearchBatchCounter
from quant_swarm.core.threshold_commit import ThresholdDerivation, CommittedThreshold
from quant_swarm.core.invariant import InvariantRegistry, InvariantViolation
from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.main_tier.l1_favor.failure import FailureType

from quant_swarm.core.events import FAILURE_RECORDED, QUOTA_RECLAIMED, ROUND_ENDED, ROUND_STARTED

# 区分「调用方未显式传 mode」与「显式传了 production」：绑定研究模式后，
# 前者由绑定派生（探索态 → exploratory），后者若与绑定冲突必须硬拒。
_UNSET_MODE = object()


class GovernanceLayer:
    """L0 门面。"""

    def __init__(self,
                 config: KernelConfig = None,
                 thresholds: FrozenThresholds = None,
                 *, event_log: SqliteEventLog,
                 research_mode: Optional[ResearchMode] = None,
                 replay_context=None):
        self.config = config or KernelConfig()
        # Q81 第 3 步：可选 N 计数 Effect 拦截上下文。默认 None = 零行为变更；
        # 注入后 record_trial 命中读回不记账（防重跑污染 FDR 分母）。
        self.replay_context = replay_context
        self.thresholds = thresholds or GLOBAL_THRESHOLDS
        self.event_log = event_log
        # 绑定研究模式后，trial mode 由模式派生：探索态运行不可能被调用方
        # 悄悄记成 production（那会让探索结果混进 N）。
        self.research_mode = research_mode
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
                     provenance: dict = None, mode=_UNSET_MODE,
                     post_hoc: bool = False,
                     suspected_post_hoc: bool = False,
                     cluster_id: str = ""):
        """记录一次试验（N 口径的唯一入口）。

        screening_level 缺省由 TrialCounter 补为 BACKTESTED（旧调用兼容）。

        绑定 `research_mode`（探索态运行）后，trial mode 由绑定派生：调用方
        未显式传 mode 则用派生值；显式传与之冲突的 mode 即
        `ResearchModeViolation`（不静默覆盖）——防止探索态结果被悄悄记成
        production 混进 N。未绑定（LLM 编排路径）行为不变，缺省仍是 production。
        """
        from quant_swarm.core.stats import ScreeningLevel
        level = screening_level or ScreeningLevel.BACKTESTED
        if self.research_mode is not None:
            derived = trial_mode_for(self.research_mode)
            if mode is _UNSET_MODE:
                mode = derived
            elif mode != derived:
                raise ResearchModeViolation(
                    f"已绑定研究模式 {self.research_mode.value}（trial mode "
                    f"应为 {derived!r}），调用方显式传 mode={mode!r} 与之冲突；"
                    "拒绝静默覆盖，探索态结果不得被记成 production"
                )
        elif mode is _UNSET_MODE:
            mode = "production"

        # Q81 第 3 步：可选 N Effect 拦截（默认 replay_context=None → 零行为变更）。
        # 命中即从 TRIAL_RECORDED 事件 payload 读回 TrialRecord，压根不调记账，
        # 因此不增 N、不写 trials 表、不重复 append TRIAL_RECORDED。
        effect_meta = None
        effect_scope = None
        ctx = self.replay_context
        if ctx is not None:
            from quant_swarm.core.effect.trial_replay import (
                RESUME, READ_ONLY, TrialEffectMeta, TrialReplayStop,
                compute_trial_effect_key, resolve_trial_replay,
            )
            from quant_swarm.core.events import EFFECT_REPLAYED
            from quant_swarm.core.effect.event_meta import (
                attach_effect, build_effect_payload,
            )
            key = compute_trial_effect_key(
                ctx, batch_id=batch_id, hid=hid, screening_level=level,
                narrative_hash=narrative_hash, policy_hash=policy_hash,
                mode=mode,
            )
            decision = resolve_trial_replay(ctx, key)
            if decision.hit:
                if ctx.mode == RESUME:
                    # 留痕：命中读回一次（replay_count 由 fold 派生，不重复计费）。
                    self.event_log.append(
                        EFFECT_REPLAYED,
                        attach_effect(
                            {"op": "gov.record_trial", "hid": hid},
                            build_effect_payload(
                                key, kind="STATE_WRITE", op="gov.record_trial",
                                fp=key, result_ref=decision.event_ref,
                                replayed=True,
                            ),
                        ),
                        scope={"run_id": ctx.run_id},
                    )
                return decision.trial_record
            if ctx.mode == READ_ONLY:
                raise TrialReplayStop(
                    f"READ_ONLY 模式 N Effect 未命中: batch={batch_id} "
                    f"hid={hid} level={level.value}（停止，零 append）")
            # RESUME 未命中：正常记账，但把 _effect 并入 TRIAL_RECORDED 同一次
            # append（原子性——分开写会留下崩溃窗口导致恢复重记）。
            meta_obj = TrialEffectMeta(run_id=ctx.run_id, effect_key=key)
            effect_meta = meta_obj.to_payload()
            effect_scope = meta_obj.scope

        return self.trials.record_trial(
            batch_id, hid, net_sharpe, n_obs,
            screening_level=level,
            narrative_hash=narrative_hash, policy_hash=policy_hash,
            dedup_skipped=dedup_skipped,
            consume_backtest=consume_backtest,
            provenance=provenance, mode=mode,
            post_hoc=post_hoc, suspected_post_hoc=suspected_post_hoc,
            cluster_id=cluster_id,
            effect_meta=effect_meta, effect_scope=effect_scope,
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