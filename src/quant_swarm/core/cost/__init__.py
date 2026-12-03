"""
core.cost 包入口。

re-export 成本模型的所有公开接口。
"""
from quant_swarm.core.cost.scenario import (
    CostScenario, CostScenarioName,
    get_scenario, all_scenarios, DEFAULT_SCENARIOS,
)
from quant_swarm.core.cost.cost_model import (
    CostModel, CostBreakdown, apply_costs,
)
from quant_swarm.core.cost.sensitivity import (
    SensitivityAnalyzer, SensitivityReport, ScenarioSharpe,
)
from quant_swarm.core.cost.capacity import (
    CapacityCurve, CapacityEstimator, CapacityReport, CapacityTier,
    TIER_BOUNDARIES, TIER_MONITOR_FREQUENCY_DAYS,
)
from quant_swarm.core.cost.honesty import (
    HonestyAnalyzer, ResidualOptimismReport,
)

__all__ = [
    # 情景
    "CostScenario", "CostScenarioName",
    "get_scenario", "all_scenarios", "DEFAULT_SCENARIOS",
    # 成本模型
    "CostModel", "CostBreakdown", "apply_costs",
    # 敏感性
    "SensitivityAnalyzer", "SensitivityReport", "ScenarioSharpe",
    # 容量
    "CapacityCurve", "CapacityEstimator", "CapacityReport", "CapacityTier",
    "TIER_BOUNDARIES", "TIER_MONITOR_FREQUENCY_DAYS",
    # 诚实标注
    "HonestyAnalyzer", "ResidualOptimismReport",
]