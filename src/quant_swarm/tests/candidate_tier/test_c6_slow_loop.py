"""
C6 慢环测试。

1. 前向验证输出 CI
2. 双向盲样：匿名映射
3. 独立存储
4. 聚合视图不暴露 fid
5. 审批协议：风控先、PM 后
6. 审批判据
7. 审批记录可审计
8. shadow mode
"""
import pytest
import numpy as np

from quant_swarm.candidate_tier.c6_slow_loop import (
    ForwardTester, DualBlindAuditor, ApprovalProtocol,
    ApprovalRole, ApprovalDecision, SlowLoop,
)


def test_forward_test_ci():
    tester = ForwardTester(confidence=0.95, min_obs=30)
    rng = np.random.default_rng(42)
    returns = rng.normal(0.002, 0.01, 252)
    result = tester.test("f1", returns, test_period="monthly")
    assert result.forward_sharpe > 0
    assert result.forward_ci_low < result.forward_sharpe < result.forward_ci_high


def test_forward_test_insufficient_obs():
    tester = ForwardTester(min_obs=30)
    returns = np.array([0.001] * 10)
    result = tester.test("f1", returns)
    assert result.n_obs == 10
    assert result.forward_sharpe == 0.0


def test_dual_blind_anonymity(tmp_path):
    audit_path = str(tmp_path / "audit.jsonl")
    auditor = DualBlindAuditor(auditor_seed=999, audit_log_path=audit_path)
    fids = [f"f{i}" for i in range(10)]
    anon = auditor._anonymize(fids)
    for fid, aid in anon.items():
        assert aid != fid
        assert aid.startswith("audit_")
    anon2 = auditor._anonymize(fids)
    assert anon == anon2


def test_isolated_audit_log(tmp_path):
    audit_path = str(tmp_path / "audit.jsonl")
    auditor = DualBlindAuditor(
        audit_ratio=0.2, min_audit=2, auditor_seed=999,
        audit_log_path=audit_path,
    )
    forward = {f"f{i}": {"forward_sharpe": 0.5, "forward_ci_low": 0.4}
               for i in range(10)}
    auditor.audit_round(forward)
    from pathlib import Path
    assert Path(audit_path).exists()
    agg = auditor.get_aggregate()
    assert agg["n_total_records"] == 10
    assert agg["n_audited"] == 2


def test_approval_protocol_approved(tmp_path):
    approval_path = str(tmp_path / "approval.jsonl")
    protocol = ApprovalProtocol(
        forward_ci_threshold=0.3,
        marginal_gain_threshold=0.02,
        approval_log_path=approval_path,
    )
    result = protocol.submit(
        fid="f1", forward_ci_low=0.5, audit_passed=True,
        capacity_tier="tier_medium", marginal_gain=0.05,
    )
    assert result["status"] == "approved"
    assert len(result["records"]) == 2
    assert result["records"][0].role == ApprovalRole.RISK_OFFICER
    assert result["records"][1].role == ApprovalRole.PORTFOLIO_MANAGER


def test_approval_protocol_rejected_by_risk(tmp_path):
    approval_path = str(tmp_path / "approval.jsonl")
    protocol = ApprovalProtocol(approval_log_path=approval_path)
    result = protocol.submit(
        fid="f1", forward_ci_low=0.1, audit_passed=True,
        capacity_tier="tier_medium", marginal_gain=0.05,
    )
    assert result["status"] == "rejected"
    assert len(result["records"]) == 1


def test_approval_protocol_rejected_by_pm(tmp_path):
    approval_path = str(tmp_path / "approval.jsonl")
    protocol = ApprovalProtocol(approval_log_path=approval_path)
    result = protocol.submit(
        fid="f1", forward_ci_low=0.5, audit_passed=True,
        capacity_tier="tier_medium", marginal_gain=0.01,
    )
    assert result["status"] == "rejected"
    assert len(result["records"]) == 2


def test_slow_loop_shadow(tmp_event_log, tmp_path):
    audit_path = str(tmp_path / "audit.jsonl")
    approval_path = str(tmp_path / "approval.jsonl")
    slow = SlowLoop(event_log=tmp_event_log, 
        forward_tester=ForwardTester(min_obs=30),
        auditor=DualBlindAuditor(
            audit_ratio=0.2, min_audit=2, audit_log_path=audit_path),
        approval=ApprovalProtocol(approval_log_path=approval_path),
    )
    rng = np.random.default_rng(42)
    forward_returns = {f"f{i}": rng.normal(0.002, 0.01, 252) for i in range(10)}
    capacity_tiers = {f"f{i}": "tier_medium" for i in range(10)}
    marginal_gains = {f"f{i}": 0.05 for i in range(10)}
    result = slow.run_round(forward_returns, capacity_tiers, marginal_gains)
    assert result.shadow
    assert result.n_forward_tested == 10
    assert result.n_audited == 2