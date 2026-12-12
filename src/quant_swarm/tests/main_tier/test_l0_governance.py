"""
L0 治理测试（v3.1 九条纪律）。

1. 三层配额消耗 + 超额抛异常
2. 动态回收不虚增
3. 试验 N 按批次记账（跨轮累积）
4. 阈值 commit 后禁止二次 commit
5. 不变核心篡改被拦截
6. 难度信号只调整搜索侧
7. 失败计数差异化（门控拒绝立即剪枝）
8. 轮次开始/结束事件流
9. 治理层透传核心接口
"""
import pytest

from quant_swarm.main_tier.l0_governance import GovernanceLayer, BudgetExceeded
from quant_swarm.main_tier.l0_governance.threshold_lifecycle import L0ThresholdLifecycle
from quant_swarm.main_tier.l0_governance.difficulty_signal import SearchSideAdjustment
from quant_swarm.main_tier.l1_favor.failure import FailureType
from quant_swarm.core.config import KernelConfig
from quant_swarm.core.event_log import SqliteEventLog


def _make_gov(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    return GovernanceLayer(KernelConfig(), event_log=log), log


def test_quota_consume_and_exceed(tmp_path):
    gov, _ = _make_gov(tmp_path)
    q = gov.start_round(budget_n=20)
    assert q.token_total == 200_000
    gov.consume_token(100_000)
    assert gov.quota.current.token_remaining == 100_000
    with pytest.raises(BudgetExceeded) as exc_info:
        gov.consume_token(150_000)
    assert exc_info.value.resource == "token"


def test_reclaim_no_inflation(tmp_path):
    gov, _ = _make_gov(tmp_path)
    gov.start_round(budget_n=20)
    gov.consume_token(100_000)
    gov.reclaim(token=50_000)
    assert gov.quota.current.token_remaining == 150_000
    gov.reclaim(token=1_000_000)
    assert gov.quota.current.token_remaining == 200_000


def test_trial_n_by_batch(tmp_path):
    gov, _ = _make_gov(tmp_path)
    gov.start_round(budget_n=20)
    for i in range(3):
        gov.record_trial("batch_001", f"h_{i}", 0.4, 252)
    gov.end_round()
    assert gov.get_trial_n("batch_001") == 3

    gov.start_round(budget_n=20)
    gov.record_trial("batch_001", "h_3", 0.5, 252)
    gov.end_round()
    assert gov.get_trial_n("batch_001") == 4

    gov.start_round(budget_n=20)
    gov.record_trial("batch_002", "h_4", 0.6, 252)
    gov.end_round()
    assert gov.get_trial_n("batch_002") == 1
    assert gov.get_trial_n("batch_001") == 4


def test_threshold_commit_once(tmp_path):
    gov, log = _make_gov(tmp_path)
    gov.start_round(budget_n=20)
    ct = gov.get_committed_thresholds()
    assert ct.commit_hash
    # 二次 commit 通过 L0ThresholdLifecycle 应被拒
    with pytest.raises(Exception):
        gov.threshold_lifecycle._committer.commit(
            gov.thresholds, ct.derivation,
        )


def test_invariant_tamper_detected(tmp_path):
    gov, _ = _make_gov(tmp_path)
    core = gov.get_invariant(purpose="test", requester="test")
    gov.assert_invariant_unchanged(core, requester="test")
    tampered = dict(core)
    tampered["risk_breaker"] = dict(core["risk_breaker"])
    tampered["risk_breaker"]["max_leverage"] = 10.0
    with pytest.raises(Exception):
        gov.assert_invariant_unchanged(tampered, requester="test")


def test_difficulty_signal_search_side_only(tmp_path):
    gov, _ = _make_gov(tmp_path)
    adj = gov.evaluate_difficulty([0, 1, 0, 1])
    assert adj.exploration_ratio > 0.2
    assert adj.escalate
    assert not hasattr(adj, "threshold")
    assert not hasattr(adj, "dsr_threshold")


def test_failure_pruning(tmp_path):
    gov, _ = _make_gov(tmp_path)
    gov.start_round(budget_n=20)
    for i in range(3):
        assert not gov.record_failure("h_syntax", FailureType.SYNTAX)
    assert gov.record_failure("h_syntax", FailureType.SYNTAX)
    assert gov.is_pruned("h_syntax")

    assert gov.record_failure("h_gate", FailureType.GATE_REJECTED)
    assert gov.is_pruned("h_gate")

    assert not gov.is_pruned("h_other")


def test_round_events_logged(tmp_path):
    gov, log = _make_gov(tmp_path)
    gov.start_round(budget_n=20)
    gov.end_round()
    assert len(log.query("round_started")) == 1
    assert len(log.query("round_ended")) == 1


def test_governance_passes_through(tmp_path):
    gov, _ = _make_gov(tmp_path)
    gov.start_round(budget_n=20)
    gov.consume_token(100)
    gov.consume_compute(1.0)
    gov.consume_backtest(1)
    q = gov.quota.current
    assert q.token_remaining == 200_000 - 100
    assert q.compute_remaining == 600.0 - 1.0