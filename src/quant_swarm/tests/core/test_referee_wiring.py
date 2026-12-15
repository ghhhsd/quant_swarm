"""Q59 接线守卫：裁判判定写进 decisions，但不产分数（v2 §2.4）。

此前 `record_decision` 已支持 `referee/score_id` 字段，`NightlyGrader` 也写
一条 grading 行，但没有任何裁判判定进入事实投影——「裁判不产分数」只是
调用方没犯错，不是结构约束。本文件钉死：裁判子进程产出三票判定 → 写口
按 referee/verdict/score_id 落 decisions，且分数行数值不因判定改变。
"""
from __future__ import annotations

import ast
from pathlib import Path

from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.core.experiment_anchor import ExperimentAnchor
from quant_swarm.core.invariant.referee_isolate import (
    RefereeEvidence, IsolatedReferee,
)
from quant_swarm.main_tier.l7_agent_evolution.nightly_grader import NightlyGrader

ROOT = Path(__file__).resolve().parents[4]
# Q90 G3：编排器真相源已迁 qorchestrator；旧路径是 shim，静态扫描须指向真相源。
ORCHESTRATOR = ROOT / "src" / "qorchestrator" / "orchestrator.py"


def _anchor() -> ExperimentAnchor:
    return ExperimentAnchor(
        data_version="hfq-v3", code_version="6.24.0",
        provider="STUB", model="stub", prompt_hash="p1",
        threshold_version="t1", seed=1,
    )


def _grade(log, *, verdicts=None) -> None:
    NightlyGrader(log, None).grade(
        date="round_1", fid="h1", target_skill="codegen",
        debate_divergence=0.3, codegen_admitted=True,
        realized_sharpe_raw=1.2, regime="sideways",
        anchor=_anchor(), referee_verdicts=verdicts,
    )


def test_referee_verdicts_write_decisions_with_score_id():
    """三票判定落 decisions，带 referee 角色与 score_id 外键。"""
    log = SqliteEventLog(":memory:")
    evidence = RefereeEvidence(
        hid="h1", metrics={"sharpe": 1.2}, expression="factor-expression")
    raw = IsolatedReferee().run_in_subprocess(evidence)
    assert len(raw) == 3 and all(isinstance(v, dict) for v in raw)
    _grade(log, verdicts=raw)

    rows = log._conn.execute(
        "SELECT referee, verdict, score_id FROM decisions "
        "WHERE action='referee' ORDER BY referee").fetchall()
    assert [r[0] for r in rows] == [
        "position_reviewer", "risk_guard", "validator"]
    assert {r[1] for r in rows} <= {"admitted", "rejected"}
    score_id = log._conn.execute(
        "SELECT score_id FROM scores").fetchone()[0]
    assert all(r[2] == score_id for r in rows), "判定未引用同一 score_id"


def test_referee_verdicts_do_not_change_score():
    """负向对照：裁判全票拒绝也不得改变分数值（裁判不产分数）。"""
    plain, judged = SqliteEventLog(":memory:"), SqliteEventLog(":memory:")
    _grade(plain)
    _grade(judged, verdicts=[
        {"role": "validator", "admitted": False,
         "reason": "denied", "evidence_hash": "e1"},
    ])
    value_plain = plain._conn.execute("SELECT value FROM scores").fetchone()[0]
    value_judged = judged._conn.execute("SELECT value FROM scores").fetchone()[0]
    assert value_judged == value_plain
    assert judged._conn.execute(
        "SELECT verdict FROM decisions WHERE action='referee'").fetchone()[0] \
        == "rejected"


def test_orchestrator_uses_subprocess_referee_by_default():
    """静态守卫：生产接线默认用子进程边界，不是同进程 judge。"""
    tree = ast.parse(ORCHESTRATOR.read_text(encoding="utf-8"))
    attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    assert "run_in_subprocess" in attrs, (
        "编排器未接子进程裁判，物理隔离退化成同进程")
    src = ORCHESTRATOR.read_text(encoding="utf-8")
    assert "referee_verdicts=verdicts" in src, (
        "裁判判定未传给评分写口")
