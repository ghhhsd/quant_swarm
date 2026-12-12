"""阈值 commit 测试。"""
import pytest

from quant_swarm.core.threshold_commit import (
    ThresholdCommitter, ThresholdDerivation, ThresholdViolation,
)
from quant_swarm.core.config import FrozenThresholds


def test_commit_with_derivation(tmp_path):
    from quant_swarm.core.event_log import SqliteEventLog
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    committer = ThresholdCommitter(log)
    derivation = ThresholdDerivation(
        budget_n=50, acceptable_fdr=0.10, acceptable_dsr=0.95,
        calibration_note="test",
    )
    committed = committer.commit(FrozenThresholds(), derivation)
    assert committed.verify_integrity()
    assert committed.derivation.budget_n == 50


def test_second_commit_rejected(tmp_path):
    from quant_swarm.core.event_log import SqliteEventLog
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    committer = ThresholdCommitter(log)
    d = ThresholdDerivation(50, 0.10, 0.95)
    committer.commit(FrozenThresholds(), d)
    with pytest.raises(ThresholdViolation):
        committer.commit(FrozenThresholds(), d)


def test_hash_includes_derivation(tmp_path):
    from quant_swarm.core.event_log import SqliteEventLog
    log1 = SqliteEventLog(str(tmp_path / "e1.jsonl"))
    log2 = SqliteEventLog(str(tmp_path / "e2.jsonl"))
    th = FrozenThresholds()
    c1 = ThresholdCommitter(log1)
    c2 = ThresholdCommitter(log2)
    c1.commit(th, ThresholdDerivation(50, 0.10, 0.95))
    c2.commit(th, ThresholdDerivation(100, 0.10, 0.95))
    assert c1.get().commit_hash != c2.get().commit_hash


def test_governance_context_logged(tmp_path):
    from quant_swarm.core.event_log import SqliteEventLog
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    committer = ThresholdCommitter(log)
    committer.commit(
        FrozenThresholds(),
        ThresholdDerivation(50, 0.10, 0.95),
        governance_context={"round_idx": 3, "triggered_by": "test"},
    )
    events = log.query("threshold_committed")
    assert len(events) == 1
    assert events[0].payload["governance_context"]["round_idx"] == 3