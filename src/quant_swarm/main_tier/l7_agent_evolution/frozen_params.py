"""L7 评分冻结参数。走 core/threshold_commit.py 的 ThresholdCommitter。

依据状态：
- 0.15/0.5 区间、1.0/0.7/0.5 分值：无文献依据，标注"待消融校准"。
- 合成权重：本身是消融维度（见 L7 v3 设计 §9.4）。

v5.3 P0-2 修正：
- 参数不再只是模块级常量，而是走 ThresholdCommitter.commit()。
- L7 用独立的 ThresholdCommitter 实例（因为 ThresholdCommitter 的 _committed 是单例）。
- grading 参数全部走 ThresholdDerivation.calibration_note（JSON），
  不进 FrozenThresholds 字段（避免污染 L5 的 GLOBAL_THRESHOLDS 哈希）。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, asdict
from typing import Dict, Optional

from quant_swarm.core.config import FrozenThresholds
from quant_swarm.core.threshold_commit import (
    ThresholdCommitter, ThresholdDerivation, CommittedThreshold,
)
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG


@dataclass(frozen=True)
class GradingParams:
    """评分参数（冻结）。"""
    # 辩论质量区间映射（无文献依据，待消融校准）
    # v5.6 B-1 语义对齐：divergence 现在由 compute_stance_divergence 产生
    # （对同一主张的立场分歧 = (bull+bear)/2，双方都强=高分歧）。
    # 数值保持冻结不变：0.15-0.5 表示"有实质对抗但未完全撕裂"是健康辩论。
    # 关键解耦：L7 评辩论质量用 peak_divergence，收敛判据用 final_divergence，
    # 因此"成功收敛"不再被 L7 当成低质量惩罚（消除原语义冲突）。
    debate_quality_divergence_optimal_low: float = 0.15
    debate_quality_divergence_optimal_high: float = 0.5
    debate_quality_score_optimal: float = 1.0
    debate_quality_score_too_low: float = 0.7
    debate_quality_score_too_high: float = 0.5
    # 合成权重（本身是消融维度）
    skill_score_weight_debate: float = 0.3
    skill_score_weight_codegen: float = 0.3
    skill_score_weight_sharpe: float = 0.4

    def to_dict(self) -> Dict[str, float]:
        return asdict(self)

    def validate(self) -> None:
        """校验参数合法性（显式抛错，不依赖 assert——python -O 下 assert 失效）。"""
        if (self.debate_quality_divergence_optimal_low
                >= self.debate_quality_divergence_optimal_high):
            raise ValueError(
                "debate_quality_divergence_optimal_low 必须小于 _high")
        w_sum = (self.skill_score_weight_debate
                 + self.skill_score_weight_codegen
                 + self.skill_score_weight_sharpe)
        if abs(w_sum - 1.0) >= 1e-9:
            raise ValueError(f"合成权重之和须为 1.0，当前 {w_sum}")


@dataclass(frozen=True)
class VerificationParams:
    """within-skill 复核参数。"""
    before_window: int = 30
    after_window: int = 30
    min_sample: int = 10
    retract_after_consecutive_nonsignificant: int = 2
    mde_default: float = 0.05


GRADING_PARAMS = GradingParams()
GRADING_PARAMS.validate()
# 兼容旧测试/调用方的别名（冻结语义不变）。
FROZEN_GRADING_PARAMS = GRADING_PARAMS
VERIFICATION_PARAMS = VerificationParams()


def _build_derivation(grading: GradingParams,
                      budget_n: int,
                      acceptable_fdr: float,
                      acceptable_dsr: float) -> ThresholdDerivation:
    """构造 ThresholdDerivation。grading 参数全部走 calibration_note。"""
    return ThresholdDerivation(
        budget_n=budget_n,
        acceptable_fdr=acceptable_fdr,
        acceptable_dsr=acceptable_dsr,
        calibration_note=json.dumps(
            {"grading_params": grading.to_dict(),
             "basis": "无文献依据，待消融校准；合成权重本身是消融维度"},
            sort_keys=True, ensure_ascii=False,
        ),
    )


class GradingThresholdManager:
    """L7 评分的阈值管理器（独立于 L5 的 ThresholdCommitter）。

    FrozenThresholds 用默认占位实例（14 个字段全默认值），
    grading 参数全走 ThresholdDerivation.calibration_note，
    两套 commit 互不污染。
    """

    def __init__(self, event_log: Optional[EventLog] = None):
        self._committer = ThresholdCommitter(
            event_log=event_log or GLOBAL_EVENT_LOG)

    def commit_grading(
            self,
            grading: GradingParams = GRADING_PARAMS,
            budget_n: int = 100,
            acceptable_fdr: float = 0.10,
            acceptable_dsr: float = 1.0,
    ) -> CommittedThreshold:
        """提交 L7 评分参数。"""
        thresholds = FrozenThresholds()  # 默认占位
        derivation = _build_derivation(
            grading, budget_n, acceptable_fdr, acceptable_dsr)
        return self._committer.commit(thresholds, derivation)

    def get(self) -> CommittedThreshold:
        return self._committer.get()

    def verify(self) -> bool:
        return self._committer.verify()

# TODO(v5.3): GradingThresholdManager 需要在 P0 阶段调用一次 commit_grading()，
#   否则 L7 的 grading 参数没有正式冻结。
#   为什么：v5.1 有冻结机制，但 L7 参数尚未 commit。
#   预期阶段：P0（PromptGate 上线前）
#   关联组件：core/threshold_commit.py