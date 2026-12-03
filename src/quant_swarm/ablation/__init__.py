"""横切层：消融与可证伪基准。"""
# v5.5：测试与部分脚本历史上从 ablation 导入 PortfolioConfig，
# 其权威定义在 core.portfolio，此处 re-export 保持兼容。
from quant_swarm.core.portfolio import PortfolioConfig
from quant_swarm.ablation.efficacy_budget import (
    EfficacyBudget, CommittedBudget, EfficacyBudgetRegistry,
    BudgetViolation, EffectSize, MarketRegime, classify_effect_size,
)
from quant_swarm.ablation.power_analysis import PowerAnalyzer, PowerResult
from quant_swarm.ablation.regime_split import (
    classify_market_regimes, split_by_regime, split_batch_by_regime,
)
from quant_swarm.ablation.layer_switch import LayerSwitch, SwitchState, identity_filter
from quant_swarm.ablation.layer_state import (
    LayerStatus, TransitionAction, StateTransition, LayerStateRegistry,
)
from quant_swarm.ablation.promotion import PromotionDecision, PromotionProtocol
from quant_swarm.ablation.comparator import (
    AblationComparator, AblationResult, BatchPnL,
)
from quant_swarm.ablation.minimal_kernel import MinimalKernel, KernelResult
from quant_swarm.ablation.runner import (
    AblationVariant, AblationRunResult, generate_variants, run_ablation,
)
from quant_swarm.ablation.falsifiable_baseline import (
    FalsifiableBaseline, RegimeBaseline, BaselineBuilder,
)
from quant_swarm.ablation.orchestrator import (
    AblationOrchestrator, CrossCuttingReport, LayerAblationReport,
)

__all__ = [
    "PortfolioConfig",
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
    "AblationVariant", "AblationRunResult", "generate_variants", "run_ablation",
    # 可证伪基准
    "FalsifiableBaseline", "RegimeBaseline", "BaselineBuilder",
    # 编排器
    "AblationOrchestrator", "CrossCuttingReport", "LayerAblationReport",
]