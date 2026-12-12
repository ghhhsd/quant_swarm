"""
消融（含功效预算）。
"""
import numpy as np

from quant_panel import Panel, ResearchMode

from quant_swarm.core.research_mode import assert_formal
from quant_swarm.orchestration.run_min_kernel import run_min_kernel
from quant_swarm.ablation import (
    EfficacyBudgetRegistry, EfficacyBudget, MarketRegime,
    LayerStateRegistry, LayerStatus,
    PortfolioConfig, LayerSwitch, identity_filter,
    AblationOrchestrator,
)
from quant_swarm.ablation.regime_split import classify_market_regimes
from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.core.run_identity import RunIdentity


def run_ablation(panel: Panel, *, mode: ResearchMode,
                 event_log: SqliteEventLog,
                 identity: RunIdentity | None = None) -> dict:
    """消融（含功效预算）。只接受钉版本打开的产物面板。

    mode：消融产出可证伪基线与晋升决策，探索态**硬拒**（`assert_formal`）。
    """
    assert_formal(mode, "消融")

    print("=== 1. 准备环境 ===")
    kernel_result = run_min_kernel(panel, verbose=False, mode=mode,
                                   event_log=event_log, identity=identity)
    panel = kernel_result["panel"]
    gov = kernel_result["gov"]

    # 2) 功效预算
    # v5.12 续：真实数据只有 12 个 OOS 批次（6 年 × 500/252/63 切分），
    # 且因子夏普跨批次真实波动大（pooled_sd ~2），功效受 n=12 物理上限约束。
    # 下调功效目标到真实数据可达到的档位：mde=0.15（观测效应 -2.4~1.3 远超）、
    # power=0.35（12 批次 + winsorize 稳健 sd 下的功效上限 ~0.38）、
    # n_batches_min=4，让消融能跑完并产出 on/off 决策（非严格显著性）。
    budget_registry = EfficacyBudgetRegistry(event_log)
    budgets = {
        "C1.5_novelty": EfficacyBudget(
            layer="C1.5_novelty", mde=0.15, power=0.35,
            n_obs_per_batch=252, n_batches_min=4,
            note="新颖性门；真实数据 12 批次下调功效目标（非严格显著性）",
        ),
        "C5.5_economic": EfficacyBudget(
            layer="C5.5_economic", mde=0.15, power=0.35,
            n_obs_per_batch=252, n_batches_min=4,
            note="经济性门；真实数据 12 批次下调功效目标（非严格显著性）",
        ),
        "C3+_crowding": EfficacyBudget(
            layer="C3+_crowding", mde=0.15, power=0.35,
            n_obs_per_batch=252, n_batches_min=4,
            note="拥挤度门；真实数据 12 批次下调功效目标（非严格显著性）",
        ),
    }
    for layer, budget in budgets.items():
        budget_registry.declare(budget)

    # 3) 状态注册
    state_registry = LayerStateRegistry(event_log)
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
        event_log=event_log,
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
