"""
三档成本场景（委托 core.cost）。
"""
from core.cost import (
    CostScenario, CostScenarioName,
    get_scenario, all_scenarios, DEFAULT_SCENARIOS,
)

__all__ = [
    "CostScenario", "CostScenarioName",
    "get_scenario", "all_scenarios", "DEFAULT_SCENARIOS",
]