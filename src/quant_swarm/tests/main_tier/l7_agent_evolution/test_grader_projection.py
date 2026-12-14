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
from quant_swarm.core.research.research_policy import ResearchPolicy
from quant_swarm.main_tier.l7_agent_evolution.nightly_grader import NightlyGrader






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




