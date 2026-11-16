"""L7 评分冻结参数。进 core/threshold_commit.py 的 frozen_thresholds。

依据状态：
- 0.15/0.5 区间、1.0/0.7/0.5 分值：无文献依据，标注"待消融校准"。
- 合成权重：本身是消融维度（见 L7 v3 设计 §9.4）。
禁止运行期漂移；更新走 threshold_commit 正式流程。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict


@dataclass(frozen=True)
class GradingParams:
    """评分参数（冻结）。"""
    # 辩论质量区间映射（无文献依据，待消融校准）
    debate_quality_divergence_optimal_low: float = 0.15
    debate_quality_divergence_optimal_high: float = 0.5
    debate_quality_score_optimal: float = 1.0
    debate_quality_score_too_low: float = 0.7
    debate_quality_score_too_high: float = 0.5
    # 合成权重（本身是消融维度，见 §9.4）
    skill_score_weight_debate: float = 0.3
    skill_score_weight_codegen: float = 0.3
    skill_score_weight_sharpe: float = 0.4

    def to_dict(self) -> Dict[str, float]:
        return self.__dict__.copy()

    def validate(self) -> None:
        """校验参数合法性。"""
        assert self.debate_quality_divergence_optimal_low < self.debate_quality_divergence_optimal_high
        w_sum = (self.skill_score_weight_debate
                 + self.skill_score_weight_codegen
                 + self.skill_score_weight_sharpe)
        assert abs(w_sum - 1.0) < 1e-9, f"合成权重之和须为 1.0，当前 {w_sum}"


FROZEN_GRADING_PARAMS = GradingParams()
FROZEN_GRADING_PARAMS.validate()


@dataclass(frozen=True)
class VerificationParams:
    """within-skill 复核参数。"""
    before_window: int = 30
    after_window: int = 30
    min_sample: int = 10
    retract_after_consecutive_nonsignificant: int = 2
    mde_default: float = 0.05


VERIFICATION_PARAMS = VerificationParams()

# TODO(v5.3): 上述参数需通过 core/threshold_commit.py 提交为 grading-v3.0 版本。
#   为什么：v5.1 已有冻结阈值机制，但 L7 的评分参数尚未正式 commit。
#   预期阶段：P0（PromptGate 上线前）
#   关联组件：core/threshold_commit.py