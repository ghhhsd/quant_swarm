"""
候选层 shadow mode 并行。
"""
from typing import List
import datetime as _dt
import numpy as np
import polars as pl

from quant_swarm.core.events import SHADOW_STARTED, SHADOW_ENDED
from quant_swarm.candidate_tier.shadow_output import ShadowOutput, ShadowRecord
from quant_swarm.orchestration.run_min_kernel import run_min_kernel
from quant_swarm.candidate_tier.c1_5_novelty import (
    KnownFactorLibrary, SemanticDistance, ASTDistance,
    HeterogeneousGenerator, NoveltyGate, NoveltyThresholdCommitter,
)
from quant_swarm.candidate_tier.c3_plus_crowding import CrowdingGate
from quant_swarm.candidate_tier.c5_5_economic import EconomicGate
from quant_swarm.candidate_tier.c6_slow_loop import (
    SlowLoop, ForwardTester, DualBlindAuditor, ApprovalProtocol,
)
from quant_swarm.core.event_log import SqliteEventLog


def run_shadow(n_days: int = 1200, n_assets: int = 50,
               data_source: str = "synthetic",
               layout=None,
               *, event_log: SqliteEventLog) -> dict:
    """候选层 shadow 汇总。

    data_source / layout：透传给 run_min_kernel（见其 docstring，v5.12）。
    """


    print("=== 1. 最小内核跑通 ===")
    kernel_result = run_min_kernel(
        n_days, n_assets, verbose=False,
        data_source=data_source, layout=layout, event_log=event_log,
    )
    panel = kernel_result["panel"]
    gov = kernel_result["gov"]
    candidates = list(kernel_result.get("candidates", []))
    shadow = ShadowOutput()
    started_at = _dt.datetime.now(_dt.timezone.utc).isoformat()
    threshold = 0.3

    print("\n=== 2. 候选层 shadow mode 并行 ===")

    # C1.5 shadow
    library = KnownFactorLibrary()
    sem = SemanticDistance()
    ast_dist = ASTDistance()
    committer = NoveltyThresholdCommitter(event_log)
    sem_thr, ast_thr = committer.calibrate_from_library(
        library, sem, ast_dist, percentile=10.0)
    th = committer.commit(sem_thr, ast_thr, note="从学术库标定")
    novelty_gate = NoveltyGate(
        library=library, thresholds=th,
        semantic=sem, ast_dist=ast_dist,
        event_log=event_log,
    )
    gen = HeterogeneousGenerator(seed=42)
    known_codes = [f.code for f in library.get_all()]
    hyps = (gen.generate_llm(5) + gen.generate_rule_template(5) +
            gen.generate_residual(known_codes, 5) +
            gen.generate_alternative_data(5))
    decisions = novelty_gate.evaluate_batch(hyps)
    c1_summary = novelty_gate.shadow_summary(decisions)
    print(f"[C1.5 shadow] {c1_summary}")

    # C3+ shadow：消费真实候选（而非硬编码表达式）
    crowd_gate = CrowdingGate(panel, event_log=event_log)
    crowd_codes = {
        c["fid"]: c["code"] for c in candidates[:2]
    } or {"candidate_0": "ts_mean(returns, 20)"}
    crowd_decision = crowd_gate.evaluate(crowd_codes)
    print(f"[C3+ shadow] internal_overlap={crowd_decision.internal_overlap.mean_overlap:.3f}, "
          f"flagged={crowd_decision.flagged}")

    # C5.5 shadow：同样消费真实候选
    econ_gate = EconomicGate(panel, event_log=event_log)
    econ_decisions = []
    econ_candidates = candidates[:3] or [
        {"fid": "candidate_0", "code": "ts_mean(returns, 20)"}
    ]
    for candidate in econ_candidates:
        d = econ_gate.evaluate(candidate["fid"], candidate["code"])
        econ_decisions.append(d)
    econ_summary = econ_gate.shadow_summary(econ_decisions)
    print(f"[C5.5 shadow] {econ_summary}")

    # C6 shadow
    slow = SlowLoop(
        forward_tester=ForwardTester(confidence=0.95, min_obs=30),
        auditor=DualBlindAuditor(audit_ratio=0.10, min_audit=3),
        approval=ApprovalProtocol(),
        event_log=event_log,
    )
    rng = np.random.default_rng(42)
    watch_list = candidates or [
        {"fid": f"f{i}", "code": "ts_mean(returns, 20)", "net_sharpe": 0.0}
        for i in range(10)
    ]
    forward_returns = {
        c["fid"]: rng.normal(0.002, 0.01, 252) for c in watch_list
    }
    capacity_tiers = {c["fid"]: "tier_medium" for c in watch_list}
    marginal_gains = {
        c["fid"]: float(c.get("net_sharpe", 0.0)) for c in watch_list
    }
    c6_result = slow.run_round(forward_returns, capacity_tiers, marginal_gains)
    print(f"[C6 shadow] round={c6_result.round_idx}, "
          f"forward={c6_result.n_forward_tested}, "
          f"audited={c6_result.n_audited}, "
          f"approved={c6_result.n_approved}")

    ends_at = _dt.datetime.now(_dt.timezone.utc).isoformat()
    for candidate in watch_list:
        record = ShadowRecord(
            fid=candidate["fid"], expression=candidate["code"],
            started_at=started_at, ends_at=ends_at, threshold=threshold,
            net_sharpe=float(candidate.get("net_sharpe", 0.0)),
            flagged=bool(getattr(crowd_decision, "flagged", False)),
            metric=float(candidate.get("net_sharpe", 0.0)),
        )
        shadow.write(record.fid, record)
        event_log.append(SHADOW_STARTED, record.to_event_payload())
        event_log.append(SHADOW_ENDED, {
            **record.to_event_payload(),
            "decision": "shadow_completed",
        })

    return {
        "c1_summary": c1_summary,
        "c3_decision": crowd_decision,
        "c5_summary": econ_summary,
        "c6_result": c6_result,
        "shadow_aggregate": shadow.get_aggregate().to_dict()
        if hasattr(shadow.get_aggregate(), "to_dict")
        else shadow.get_aggregate(),
    }


if __name__ == "__main__":
    from quant_swarm.core.event_log.bootstrap import create_event_log
    run_shadow(event_log=create_event_log())