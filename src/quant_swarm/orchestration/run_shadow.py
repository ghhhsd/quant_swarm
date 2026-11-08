"""
候选层 shadow mode 并行。
"""
from typing import List
import numpy as np
import polars as pl

from orchestration.run_min_kernel import run_min_kernel
from candidate_tier.c1_5_novelty import (
    KnownFactorLibrary, SemanticDistance, ASTDistance,
    HeterogeneousGenerator, NoveltyGate, NoveltyThresholdCommitter,
)
from candidate_tier.c3_plus_crowding import CrowdingGate
from candidate_tier.c5_5_economic import EconomicGate
from candidate_tier.c6_slow_loop import (
    SlowLoop, ForwardTester, DualBlindAuditor, ApprovalProtocol,
)
from core.event_log import GLOBAL_EVENT_LOG


def run_shadow(n_days: int = 1200, n_assets: int = 50) -> dict:
    """候选层 shadow 汇总。"""
    print("=== 1. 最小内核跑通 ===")
    kernel_result = run_min_kernel(n_days, n_assets, verbose=False)
    panel = kernel_result["panel"]
    df = kernel_result["panel"]
    gov = kernel_result["gov"]

    print("\n=== 2. 候选层 shadow mode 并行 ===")

    # C1.5 shadow
    library = KnownFactorLibrary()
    sem = SemanticDistance()
    ast_dist = ASTDistance()
    committer = NoveltyThresholdCommitter(GLOBAL_EVENT_LOG)
    sem_thr, ast_thr = committer.calibrate_from_library(
        library, sem, ast_dist, percentile=10.0)
    th = committer.commit(sem_thr, ast_thr, note="从学术库标定")
    novelty_gate = NoveltyGate(
        library=library, thresholds=th,
        semantic=sem, ast_dist=ast_dist,
        event_log=GLOBAL_EVENT_LOG,
    )
    gen = HeterogeneousGenerator(seed=42)
    known_codes = [f.code for f in library.get_all()]
    hyps = (gen.generate_llm(5) + gen.generate_rule_template(5) +
            gen.generate_residual(known_codes, 5) +
            gen.generate_alternative_data(5))
    decisions = novelty_gate.evaluate_batch(hyps)
    c1_summary = novelty_gate.shadow_summary(decisions)
    print(f"[C1.5 shadow] {c1_summary}")

    # C3+ shadow
    crowd_gate = CrowdingGate(panel)
    crowd_decision = crowd_gate.evaluate({
        "f1": "ts_mean(returns, 20)",
        "f2": "1.0 / pe_ratio",
    })
    print(f"[C3+ shadow] internal_overlap={crowd_decision.internal_overlap.mean_overlap:.3f}, "
          f"flagged={crowd_decision.flagged}")

    # C5.5 shadow
    econ_gate = EconomicGate(panel)
    econ_decisions = []
    for code in ["ts_mean(returns, 20)", "1.0 / pe_ratio", "ts_std(returns, 20)"]:
        d = econ_gate.evaluate(f"f_{len(econ_decisions)}", code)
        econ_decisions.append(d)
    econ_summary = econ_gate.shadow_summary(econ_decisions)
    print(f"[C5.5 shadow] {econ_summary}")

    # C6 shadow
    slow = SlowLoop(
        forward_tester=ForwardTester(confidence=0.95, min_obs=30),
        auditor=DualBlindAuditor(audit_ratio=0.10, min_audit=3),
        approval=ApprovalProtocol(),
    )
    rng = np.random.default_rng(42)
    forward_returns = {
        f"f{i}": rng.normal(0.002, 0.01, 252) for i in range(10)
    }
    capacity_tiers = {f"f{i}": "tier_medium" for i in range(10)}
    marginal_gains = {f"f{i}": 0.05 for i in range(10)}
    c6_result = slow.run_round(forward_returns, capacity_tiers, marginal_gains)
    print(f"[C6 shadow] round={c6_result.round_idx}, "
          f"forward={c6_result.n_forward_tested}, "
          f"audited={c6_result.n_audited}, "
          f"approved={c6_result.n_approved}")

    return {
        "c1_summary": c1_summary,
        "c3_decision": crowd_decision,
        "c5_summary": econ_summary,
        "c6_result": c6_result,
    }


if __name__ == "__main__":
    run_shadow()