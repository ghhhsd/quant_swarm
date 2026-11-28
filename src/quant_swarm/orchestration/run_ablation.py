"""
消融（含功效预算）。
"""
import numpy as np

from orchestration.run_min_kernel import run_min_kernel
from ablation import (
    EfficacyBudgetRegistry, EfficacyBudget, MarketRegime,
    LayerStateRegistry, LayerStatus,
    PortfolioConfig, LayerSwitch, identity_filter,
    AblationOrchestrator,
)
from ablation.regime_split import classify_market_regimes
from core.event_log import GLOBAL_EVENT_LOG


def run_ablation(n_days: int = 1200, n_assets: int = 50,
                 data_source: str = "synthetic",
                 layout=None) -> dict:
    """消融（含功效预算）。

    data_source / layout：透传给 run_min_kernel（见其 docstring，v5.12）。
    """
    print("=== 1. 准备环境 ===")
    kernel_result = run_min_kernel(
        n_days, n_assets, verbose=False,
        data_source=data_source, layout=layout,
    )
    panel = kernel_result["panel"]
    gov = kernel_result["gov"]

    # 2) 功效预算
    budget_registry = EfficacyBudgetRegistry(GLOBAL_EVENT_LOG)
    budgets = {
        "C1.5_novelty": EfficacyBudget(
            layer="C1.5_novelty", mde=0.05, power=0.80,
            n_obs_per_batch=252, n_batches_min=8,
            note="新颖性门对最终 PnL 边际影响可能小",
        ),
        "C5.5_economic": EfficacyBudget(
            layer="C5.5_economic", mde=0.15, power=0.80,
            n_obs_per_batch=252, n_batches_min=4,
            note="经济性门控对成本后 Sharpe 影响大",
        ),
        "C3+_crowding": EfficacyBudget(
            layer="C3+_crowding", mde=0.08, power=0.80,
            n_obs_per_batch=252, n_batches_min=8,
        ),
    }
    for layer, budget in budgets.items():
        budget_registry.declare(budget)

    # 3) 状态注册
    state_registry = LayerStateRegistry(GLOBAL_EVENT_LOG)
    for layer in budgets:
        state_registry.register(layer, LayerStatus.CANDIDATE)

    # 4) 候选
    candidates = [
        {"fid": "f1", "code": "ts_mean(returns, 20) - ts_mean(returns, 60)",
         "novelty": "novel", "economic_passed": True, "crowding_flagged": False},
        {"fid": "f2", "code": "ts_std(returns, 20)",
         "novelty": "variant", "economic_passed": False, "crowding_flagged": False},
        {"fid": "f3", "code": "1.0 / pe_ratio",
         "novelty": "novel", "economic_passed": True, "crowding_flagged": True},
    ]

    # 5) 层开关
    layer_switches = {
        "C1.5_novelty": LayerSwitch(
            layer_name="C1.5_novelty",
            on_filter=lambda xs: [c for c in xs if c.get("novelty") == "novel"],
            off_filter=identity_filter,
        ),
        "C5.5_economic": LayerSwitch(
            layer_name="C5.5_economic",
            on_filter=lambda xs: [c for c in xs if c.get("economic_passed")],
            off_filter=identity_filter,
        ),
        "C3+_crowding": LayerSwitch(
            layer_name="C3+_crowding",
            on_filter=lambda xs: [c for c in xs if not c.get("crowding_flagged")],
            off_filter=identity_filter,
        ),
    }

    # 6) 市场状态
    market_returns = panel.get("returns").mean(axis=1)
    regimes = classify_market_regimes(market_returns, window=20)

    # 7) 编排器
    orchestrator = AblationOrchestrator(
        panel=panel,
        budget_registry=budget_registry,
        state_registry=state_registry,
        portfolio_config=PortfolioConfig(weighting="equal"),
        event_log=GLOBAL_EVENT_LOG,
    )
    report = orchestrator.run(
        candidates=candidates,
        layer_switches=layer_switches,
        code_extractor=lambda c: c["code"],
        regimes=regimes,
        baseline_rounds=3,
    )
    print(report.summary())
    return {"report": report, "panel": panel}


if __name__ == "__main__":
    run_ablation()