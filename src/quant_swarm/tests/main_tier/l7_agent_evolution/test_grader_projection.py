"""NightlyGrader 评分投影接入（v6.25 续·任务 2）。

锚点与决策接入真实评分链：
1. grade(anchor=ExperimentAnchor) 时，除 skill_graded 事件外，还落
   scores（record_anchored_score，experiment_id 由锚点派生）+ decisions
   （record_decision，一条 grading 判定行）。
2. 负向对照：无锚点（不传 anchor）时只写事件、不落投影表（向后兼容）。
3. 负向对照：FakeLog（无派生投影方法）下 grade(anchor=...) 静默跳过，
   不因缺方法而抛错（向后兼容）。
4. 跨锚点比较守卫：两个不同锚点的分数，从 scores 读回后 compare_scores
   应抛 CrossAnchorComparisonError（分数只在同锚点可比）。
"""
from __future__ import annotations

import sqlite3

import pytest

from quant_swarm.core.event_log.sqlite_event_log import SqliteEventLog
from quant_swarm.core.experiment_anchor import (
    ExperimentAnchor, AnchoredScore, compare_scores, CrossAnchorComparisonError,
)
from quant_swarm.core.research.research_policy import ResearchPolicy
from quant_swarm.main_tier.l7_agent_evolution.nightly_grader import NightlyGrader


def _anchor(provider="openai", model="gpt-4o", **overrides):
    kw = dict(
        data_version="hfq-v3",
        code_version="v6.24",
        provider=provider,
        model=model,
        prompt_hash="prompt-abc",
        threshold_version="t1",
        seed=42,
    )
    kw.update(overrides)
    return ExperimentAnchor(**kw)


def test_grade_with_anchor_projects_score_and_decision(tmp_path):
    log = SqliteEventLog(str(tmp_path / "proj.db"))
    grader = NightlyGrader(log, ResearchPolicy())
    anchor = _anchor()

    grader.grade(
        date="2026-01-01", fid="f1", target_skill="codegen",
        debate_divergence=0.3, codegen_admitted=True,
        realized_sharpe_raw=1.5, regime="bull",
        anchor=anchor,
    )

    # scores 表：一行，experiment_id 由锚点派生、producer=nightly_grader。
    srow = log._conn.execute(
        "SELECT experiment_id, producer, n, value FROM scores"
    ).fetchone()
    assert srow is not None
    assert srow[0] == anchor.experiment_id
    assert srow[1] == "nightly_grader"
    assert srow[2] == 0  # n 缺省 0（N 由系统派生，grader 不自报）
    assert srow[3] > 0.0  # skill_score 为正（bull 下 adjusted sharpe 1.5-1.2）

    # decisions 表：一条 grading 判定行，score_id 回填 FK。
    drow = log._conn.execute(
        "SELECT agent, action, score_id, verdict FROM decisions"
    ).fetchone()
    assert drow is not None
    assert drow[0] == "nightly_grader"
    assert drow[1] == "grade"
    assert drow[2] is not None  # score_id 已回填
    assert drow[3] == "graded"


def test_grade_without_anchor_keeps_event_only(tmp_path):
    """负向对照：不传 anchor 时只写事件，不落派生投影表（向后兼容）。"""
    log = SqliteEventLog(str(tmp_path / "noanchor.db"))
    grader = NightlyGrader(log, ResearchPolicy())

    grader.grade(
        date="2026-01-01", fid="f1", target_skill="codegen",
        debate_divergence=0.3, codegen_admitted=True,
        realized_sharpe_raw=1.5, regime="bull",
    )

    assert log._count("scores") == 0
    assert log._count("decisions") == 0
    # 事件仍正常写入
    assert log.size() == 1


def test_grade_with_anchor_on_fakelog_is_silent(tmp_path):
    """负向对照：FakeLog 无派生投影方法，grade(anchor=...) 静默跳过不抛错。"""

    class _FakeLog:
        def __init__(self):
            self.events = []

        def append(self, t, p):
            self.events.append((t, p))
            return type("_Ev", (), {"content_hash": "h"})()

        def query(self, *a, **k):
            return []

    log = _FakeLog()
    grader = NightlyGrader(log, ResearchPolicy())
    # 不抛错即通过（FakeLog 无 record_anchored_score/record_decision/last_insert_id）
    grader.grade(
        date="2026-01-01", fid="f1", target_skill="codegen",
        debate_divergence=0.3, codegen_admitted=True,
        realized_sharpe_raw=1.5, regime="bull",
        anchor=_anchor(),
    )
    assert len(log.events) == 1


def test_cross_anchor_comparison_rejected_on_projected_scores(tmp_path):
    """跨锚点比较守卫在真实投影数据上生效：不同锚点的分数不可比。"""
    log = SqliteEventLog(str(tmp_path / "cross.db"))
    grader = NightlyGrader(log, ResearchPolicy())

    a1 = _anchor(provider="openai", model="gpt-4o")
    a2 = _anchor(provider="openai", model="gpt-4o-2024-11-20")  # 模型漂移 → 换锚点
    assert a1.experiment_id != a2.experiment_id

    grader.grade(date="2026-01-01", fid="f1", target_skill="codegen",
                 debate_divergence=0.3, codegen_admitted=True,
                 realized_sharpe_raw=1.5, regime="bull", anchor=a1)
    grader.grade(date="2026-01-02", fid="f1", target_skill="codegen",
                 debate_divergence=0.3, codegen_admitted=True,
                 realized_sharpe_raw=1.6, regime="bull", anchor=a2)

    rows = log._conn.execute(
        "SELECT experiment_id, value FROM scores ORDER BY score_id"
    ).fetchall()
    assert len(rows) == 2
    s1 = AnchoredScore(experiment_id=rows[0][0], producer="x", value=rows[0][1])
    s2 = AnchoredScore(experiment_id=rows[1][0], producer="x", value=rows[1][1])

    # 跨锚点比较必须被拒绝——「分数变好」不得被误读为进化信号。
    with pytest.raises(CrossAnchorComparisonError):
        compare_scores(s1, s2)
