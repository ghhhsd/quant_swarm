"""横切层：消融与可证伪基准。"""
from ablation.efficacy_budget import (
    EfficacyBudget, CommittedBudget, EfficacyBudgetRegistry,
    BudgetViolation, EffectSize, MarketRegime, classify_effect_size,
)
from ablation.power_analysis import PowerAnalyzer, PowerResult
from ablation.regime_split import (
    classify_market_regimes, split_by_regime, split_batch_by_regime,
)
from ablation.layer_switch import LayerSwitch, SwitchState, identity_filter
from ablation.layer_state import (
    LayerStatus, TransitionAction, StateTransition, LayerStateRegistry,
)
from ablation.promotion import PromotionDecision, PromotionProtocol
from ablation.comparator import (
    AblationComparator, AblationResult, BatchPnL,
)
from ablation.minimal_kernel import MinimalKernel, KernelResult
from ablation.falsifiable_baseline import (
    FalsifiableBaseline, RegimeBaseline, BaselineBuilder,
)
from ablation.orchestrator import (
    AblationOrchestrator, CrossCuttingReport, LayerAblationReport,
)

__all__ = [
    # 功效预算
    "EfficacyBudget", "CommittedBudget", "EfficacyBudgetRegistry",
    "BudgetViolation", "EffectSize", "MarketRegime", "classify_effect_size",
    # 功效分析
    "PowerAnalyzer", "PowerResult",
    # 分市场状态
    "classify_market_regimes", "split_by_regime", "split_batch_by_regime",
    # 开/关定义
    "LayerSwitch", "SwitchState", "identity_filter",
    # 层状态
    "LayerStatus", "TransitionAction", "StateTransition",
    "LayerStateRegistry",
    # 晋升/降级
    "PromotionDecision", "PromotionProtocol",
    # 比较器
    "AblationComparator", "AblationResult", "BatchPnL",
    # 最小内核
    "MinimalKernel", "KernelResult",
    # 可证伪基准
    "FalsifiableBaseline", "RegimeBaseline", "BaselineBuilder",
    # 编排器
    "AblationOrchestrator", "CrossCuttingReport", "LayerAblationReport",
]