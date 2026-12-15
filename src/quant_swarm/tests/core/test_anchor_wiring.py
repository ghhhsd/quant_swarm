"""Q59 接线守卫：实验锚点从组合根进到 scores 写口（v2 §2.3）。

设计稿 §3.4 此前把锚点标为「已落地但未接生产链」——`NightlyGrader.grade`
支持 `anchor=`，但 `orchestrator.py` 调用时不传，所以 scores 派生表永远没有
锚点键。本文件钉死接线闭环：组合根构造真实锚点 → 契约白名单放行 →
Orchestrator 透传 → NightlyGrader 写 scores/decisions；不传锚点时保持原行为
（只写事件、不落派生表），构成可失败负向对照。
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.core.experiment_anchor import ExperimentAnchor
from quant_swarm.main_tier.l7_agent_evolution.nightly_grader import NightlyGrader
from quant_swarm.orchestration.contract import ResearchContext

ROOT = Path(__file__).resolve().parents[4]
ENTRY = ROOT / "scripts" / "run_agent_cycle.py"        # 公开 API shim
TRUTH = ROOT / "src" / "qops" / "composition_root.py"  # Q91 装配真相源


def _anchor(**overrides) -> ExperimentAnchor:
    fields = dict(
        data_version="hfq-v3", code_version="6.24.0",
        provider="STUB", model="stub", prompt_hash="p1",
        threshold_version="t1", seed=1,
    )
    fields.update(overrides)
    return ExperimentAnchor(**fields)


def _load_entry():
    spec = importlib.util.spec_from_file_location("_qs_entry_under_test", ENTRY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_composition_root_builds_real_anchor():
    """组合根构造的锚点六字段全部来自真实装配，且 seed 漂移换键。"""
    entry = _load_entry()
    a = entry.build_experiment_anchor(
        data_fingerprint="fp-1", llm_kind="STUB", stub_seed=1, llm=None)
    b = entry.build_experiment_anchor(
        data_fingerprint="fp-1", llm_kind="STUB", stub_seed=2, llm=None)
    assert isinstance(a, ExperimentAnchor)
    assert a.data_version == "fp-1"
    assert a.provider == "STUB" and a.model == "stub"
    assert a.code_version and a.prompt_hash and a.threshold_version
    assert a.experiment_id != b.experiment_id


def test_composition_root_passes_anchor_to_round():
    """静态接线守卫：入口把锚点作为 experiment_anchor 关键字传给回合入口。"""
    tree = __import__("ast").parse(TRUTH.read_text(encoding="utf-8"))
    calls = [n for n in __import__("ast").walk(tree)
             if isinstance(n, __import__("ast").Call)
             and getattr(n.func, "id", "") == "run_single_round"]
    assert calls, "找不到 run_single_round 调用"
    keywords = {k.arg for c in calls for k in c.keywords}
    assert "experiment_anchor" in keywords, (
        "组合根没有把实验锚点传进回合，scores 仍会无锚点写入")


def test_contract_accepts_anchor():
    """锚点必须过 ResearchContext 白名单，不能被入口校验拒绝。"""
    anchor = _anchor()
    ctx = ResearchContext.from_kwargs({"experiment_anchor": anchor})
    assert ctx.to_dict()["experiment_anchor"] is anchor


def test_grade_projects_anchored_score_and_decision():
    """正向：锚点进写口后 scores/decisions 都落行，experiment_id 从锚点派生。"""
    log = SqliteEventLog(":memory:")
    anchor = _anchor()
    grader = NightlyGrader(log, None)
    grader.grade(date="round_1", fid="h1", target_skill="codegen",
                 debate_divergence=0.3, codegen_admitted=True,
                 realized_sharpe_raw=1.2, regime="sideways", anchor=anchor)
    score = log._conn.execute(
        "SELECT experiment_id, producer FROM scores").fetchone()
    assert score is not None
    assert score[0] == anchor.experiment_id
    assert score[1] == "nightly_grader"
    decision = log._conn.execute(
        "SELECT action, verdict FROM decisions").fetchone()
    assert decision == ("grade", "graded")


def test_grade_without_anchor_writes_no_score():
    """负向对照：不传锚点保持旧行为（只写事件，不落 scores/decisions）。"""
    log = SqliteEventLog(":memory:")
    grader = NightlyGrader(log, None)
    grader.grade(date="round_1", fid="h1", target_skill="codegen",
                 debate_divergence=0.3, codegen_admitted=True,
                 realized_sharpe_raw=1.2, regime="sideways")
    assert log._conn.execute("SELECT COUNT(*) FROM scores").fetchone()[0] == 0
    assert log._conn.execute("SELECT COUNT(*) FROM decisions").fetchone()[0] == 0


def test_anchor_drift_changes_written_experiment_id():
    """seed 漂移后写口落不同 experiment_id（跨锚点不可比有事实依据）。"""
    log = SqliteEventLog(":memory:")
    grader = NightlyGrader(log, None)
    for seed in (1, 2):
        grader.grade(date="round_1", fid="h1", target_skill="codegen",
                     debate_divergence=0.3, codegen_admitted=True,
                     realized_sharpe_raw=1.2, regime="sideways",
                     anchor=_anchor(seed=seed))
    ids = {row[0] for row in log._conn.execute(
        "SELECT experiment_id FROM scores").fetchall()}
    assert len(ids) == 2, f"锚点漂移未换键: {ids}"
