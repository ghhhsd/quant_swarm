"""
横切层端到端测试。
"""
import pytest
import numpy as np

from qagents.ablation.minimal_kernel import MinimalKernel
from qagents.ablation.falsifiable_baseline import BaselineBuilder
from qkernel.ablation.efficacy_budget import EfficacyBudgetRegistry, EfficacyBudget
from qagents.ablation.layer_state import LayerStateRegistry, LayerStatus
from qkernel.portfolio import PortfolioConfig
from qkernel.ablation.layer_switch import LayerSwitch, identity_filter
from qagents.ablation.orchestrator import AblationOrchestrator
from qkernel.ablation.regime_split import classify_market_regimes
from qdata import generate_synthetic_data
from qdata import PanelBuilder
from qledger.event_log import SqliteEventLog


def _make_env(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    df = generate_synthetic_data(600, 20, seed=42)
    panel = PanelBuilder().build(df)
    return log, panel


def test_minimal_kernel_runs(tmp_path):
    log, panel = _make_env(tmp_path)
    from qledger.config import GLOBAL_KERNEL
    from qledger.trial_counter import SearchBatchCounter
    from qagents.l5_vag.gate import VaGGate
    from qagents.l0_governance import GovernanceLayer
    from qledger.config import KernelConfig

    gov = GovernanceLayer(KernelConfig(), event_log=log)
    gov.start_round(budget_n=10, triggered_by="test")

    def portfolio_sharpe_fn(codes):
        return 0.3 if codes else 0.0

    gate = VaGGate(gov, portfolio_sharpe_fn, event_log=log)
    kernel = MinimalKernel(panel, GLOBAL_KERNEL, event_log=log)
    kernel.attach_gate(gate)
    result = kernel.run(round_idx=1)
    assert result.n_tested > 0
    assert result.portfolio is not None


def test_orchestrator_runs(tmp_path):
    log, panel = _make_env(tmp_path)

    budget_registry = EfficacyBudgetRegistry(log)
    budget_registry.declare(EfficacyBudget(
        layer="C1.5_novelty", mde=0.05, n_obs_per_batch=252,
        n_batches_min=4,
    ))

    state_registry = LayerStateRegistry(log)
    state_registry.register("C1.5_novelty", LayerStatus.CANDIDATE)

    orchestrator = AblationOrchestrator(
        panel=panel,
        budget_registry=budget_registry,
        state_registry=state_registry,
        portfolio_config=PortfolioConfig(weighting="equal"),
        event_log=log,
    )

    candidates = [
        {"fid": "f1", "code": "ts_mean(returns, 20)",
         "novelty": "novel"},
        {"fid": "f2", "code": "ts_std(returns, 20)",
         "novelty": "variant"},
    ]
    layer_switches = {
        "C1.5_novelty": LayerSwitch(
            layer_name="C1.5_novelty",
            on_filter=lambda xs: [c for c in xs if c.get("novelty") == "novel"],
            off_filter=identity_filter,
        ),
    }
    market_returns = panel.get("returns").mean(axis=1)
    regimes = classify_market_regimes(market_returns, window=20)

    report = orchestrator.run(
        candidates=candidates,
        layer_switches=layer_switches,
        code_extractor=lambda c: c["code"],
        regimes=regimes,
        baseline_rounds=2,
    )
    assert report.baseline.n_rounds == 2
    assert len(report.layer_reports) == 1