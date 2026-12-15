"""
core.cost 包入口。

re-export 成本模型的所有公开接口。
"""
from qkernel.cost.scenario import (
    CostScenario, CostScenarioName,
    get_scenario, all_scenarios, DEFAULT_SCENARIOS,
)
from qkernel.cost.cost_model import (
    CostModel, CostBreakdown, apply_costs,
)
from qkernel.cost.sensitivity import (
    SensitivityAnalyzer, SensitivityReport, ScenarioSharpe,
)
from qkernel.cost.capacity import (
    CapacityCurve, CapacityEstimator, CapacityReport, CapacityTier,
    TIER_BOUNDARIES, TIER_MONITOR_FREQUENCY_DAYS,
)
from qkernel.cost.honesty import (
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