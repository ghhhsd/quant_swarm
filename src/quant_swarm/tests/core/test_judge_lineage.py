"""裁判血统测试（v6.9）：裁判阈值的版本 / 切段 / 审批。

对齐 provider 血统（model_lineage）的三件套：
1. JudgeLineage：阈值哈希变化 → 段号 +1 → 新 judge_anchor → judge_config_changed。
2. 评分序列按 judge_anchor 切段，跨段比较硬拒绝。
3. audit_judge_change：无 reason/approval_ref 的变更直接拒绝。
"""
from dataclasses import replace

import pytest

from quant_swarm.core import (
    JudgeLineage, JudgeScorePoint, judge_segment_scores,
    assert_same_judge_segment, assert_judge_series_same_segment,
    audit_judge_change,
    CrossJudgeSegmentError, UnapprovedJudgeChangeError,
    FrozenThresholds,
)
from quant_swarm.core.event_log import SqliteEventLog


def _alt_thresholds(**kw) -> FrozenThresholds:
    base = FrozenThresholds()
    return replace(base, **kw)


def test_judge_lineage_cold_start_no_change(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    jl = JudgeLineage()
    anchor = jl.observe(FrozenThresholds(), event_log=log)
    assert anchor is None  # 冷启动不是变更
    assert jl.segment() == 1
    assert jl.judge_anchor().startswith("judge@")
    assert len(log.query("judge_config_changed")) == 0


def test_judge_lineage_same_threshold_no_change(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    jl = JudgeLineage()
    jl.observe(FrozenThresholds(), event_log=log)
    anchor = jl.observe(FrozenThresholds(), event_log=log)  # 同值
    assert anchor is None
    assert jl.segment() == 1


def test_judge_lineage_change_segments(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    jl = JudgeLineage()
    jl.observe(FrozenThresholds(), event_log=log)
    changed = _alt_thresholds(fdr_alpha=0.05)  # 阈值变了
    anchor = jl.observe(changed, event_log=log)
    assert anchor is not None
    assert "seg2" in anchor
    assert jl.segment() == 2
    assert len(log.query("judge_config_changed")) == 1
    # 事件里带哈希 + 段号
    ev = log.query("judge_config_changed")[0]
    assert ev.payload["segment"] == 2
    assert "previous_judge_hash" in ev.payload
    assert "judge_hash" in ev.payload


def test_judge_segment_scores_split():
    p1 = JudgeScorePoint(seq=1, judge_anchor="judge@aaa@seg1", score=0.5)
    p2 = JudgeScorePoint(seq=2, judge_anchor="judge@aaa@seg1", score=0.6)
    p3 = JudgeScorePoint(seq=3, judge_anchor="judge@bbb@seg2", score=0.7)
    segs = judge_segment_scores([p1, p2, p3])
    assert set(segs) == {"judge@aaa@seg1", "judge@bbb@seg2"}
    assert len(segs["judge@aaa@seg1"]) == 2
    assert len(segs["judge@bbb@seg2"]) == 1


def test_assert_same_judge_segment_rejects_cross():
    a = JudgeScorePoint(seq=1, judge_anchor="judge@aaa@seg1", score=0.5)
    b = JudgeScorePoint(seq=2, judge_anchor="judge@bbb@seg2", score=0.6)
    with pytest.raises(CrossJudgeSegmentError):
        assert_same_judge_segment(a, b)


def test_assert_same_judge_segment_allows_same():
    a = JudgeScorePoint(seq=1, judge_anchor="judge@aaa@seg1", score=0.5)
    b = JudgeScorePoint(seq=2, judge_anchor="judge@aaa@seg1", score=0.6)
    assert_same_judge_segment(a, b)  # 不抛


def test_assert_judge_series_same_segment_rejects_mixed():
    pts = [
        JudgeScorePoint(seq=1, judge_anchor="judge@aaa@seg1"),
        JudgeScorePoint(seq=2, judge_anchor="judge@bbb@seg2"),
    ]
    with pytest.raises(CrossJudgeSegmentError):
        assert_judge_series_same_segment(pts)


def test_audit_judge_change_requires_approval():
    prev = FrozenThresholds()
    nxt = _alt_thresholds(fdr_alpha=0.05)
    # 无 reason / approval_ref → 拒绝
    with pytest.raises(UnapprovedJudgeChangeError):
        audit_judge_change(None, previous=prev, next_=nxt,
                           reason="", approval_ref="")
    with pytest.raises(UnapprovedJudgeChangeError):
        audit_judge_change(None, previous=prev, next_=nxt,
                           reason="调整FDR", approval_ref="")


def test_audit_judge_change_ok(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    prev = FrozenThresholds()
    nxt = _alt_thresholds(fdr_alpha=0.05)
    out = audit_judge_change(
        log, previous=prev, next_=nxt,
        reason="收紧 FDR 以降低误报", approval_ref="APR-2026-001",
    )
    assert out["changed"] is True
    assert out["previous_judge_hash"] != out["judge_hash"]
    assert len(log.query("judge_config_changed")) == 1


def test_audit_judge_change_noop_when_same():
    prev = FrozenThresholds()
    out = audit_judge_change(
        None, previous=prev, next_=FrozenThresholds(),
        reason="不变", approval_ref="APR-x",
    )
    assert out["changed"] is False
