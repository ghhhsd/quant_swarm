"""
C7 ML 非线性合成候选层门面（v3.6）。

关键设计：
1. shadow mode：产出不进主干决策链，只进消融比较。
2. 调用 MLSynthesizer 生成合成因子。
3. 记录"若启用会产出什么"，供消融对比。
4. 与 L3 演化树协作：合成因子作为新节点加入演化树，但不自动入精英池。
"""
from dataclasses import dataclass, field
from typing import List, Optional, Dict, Any
import numpy as np

from quant_swarm.main_tier.l3_evolution import (
    MLSynthesizer, MLSynthesisResult, Factor, EvolutionTree,
)
from quant_swarm.core.backtest import PanelData
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import ML_SYNTHESIS_SHADOW_DECISION

@dataclass
class SynthesisDecision:
    """合成决策。"""
    ok: bool
    new_fid: Optional[str] = None
    parent_fids: List[str] = field(default_factory=list)
    train_score: float = 0.0
    test_score: float = 0.0
    feature_importance: Dict[str, float] = field(default_factory=dict)
    reason: Optional[str] = None
    shadow: bool = True  # 恒为 True（候选层）

    def to_dict(self):
        return {
            "ok": self.ok,
            "new_fid": self.new_fid,
            "parent_fids": self.parent_fids,
            "train_score": self.train_score,
            "test_score": self.test_score,
            "feature_importance": self.feature_importance,
            "reason": self.reason,
            "shadow": self.shadow,
        }


class MLSynthesisGate:
    """
    C7 门面（shadow mode）。

    用法：
        gate = MLSynthesisGate(panel)
        decision = gate.evaluate(factors, forward_returns)
        # decision.shadow 恒为 True
        # 实际产出进入演化树，但不自动入精英池
    """

    def __init__(self, panel: PanelData,
                 synthesizer: Optional[MLSynthesizer] = None,
                 tree: Optional[EvolutionTree] = None,
                 event_log: Optional[EventLog] = None):
        self.panel = panel
        self.synthesizer = synthesizer or MLSynthesizer()
        self.tree = tree
        self.event_log = event_log or GLOBAL_EVENT_LOG

    def evaluate(self, factors: List[Factor],
                 forward_returns: np.ndarray,
                 new_fid: str = "ml_synth_001") -> SynthesisDecision:
        """评估合成。"""
        result = self.synthesizer.synthesize(
            factors=factors,
            panel=self.panel,
            forward_returns=forward_returns,
            new_fid=new_fid,
        )

        if not result.ok:
            decision = SynthesisDecision(
                ok=False, reason=result.reason,
            )
            self.event_log.append(ML_SYNTHESIS_SHADOW_DECISION,
                                  decision.to_dict())
            return decision

        # 合成因子加入演化树（只增不减），但不自动入精英池
        if self.tree is not None:
            try:
                self.tree.add(result.factor)
            except ValueError as e:
                decision = SynthesisDecision(
                    ok=False,
                    reason=f"树添加失败: {e}",
                    new_fid=new_fid,
                )
                self.event_log.append(ML_SYNTHESIS_SHADOW_DECISION,
                                      decision.to_dict())
                return decision

        decision = SynthesisDecision(
            ok=True,
            new_fid=new_fid,
            parent_fids=[f.fid for f in factors],
            train_score=result.train_score,
            test_score=result.test_score,
            feature_importance=result.feature_importance,
            shadow=True,
        )
        self.event_log.append(ML_SYNTHESIS_SHADOW_DECISION,
                              decision.to_dict())
        return decision