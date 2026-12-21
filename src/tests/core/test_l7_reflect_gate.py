"""P2 L7 reflect 条数门槛门控守卫（Q106 / Q111）。

负向对照覆盖：
1. 无锚点：累计评分 < N 跳过、= N 触发；
2. 有锚点：新增条数 < N 跳过（即使 round_idx 很大——轮次不再是触发源）、
   = N 触发；
3. 锚点可 replay：写入后新门槛按 n_grades_seen 推进，同一批不重复触发；
4. 锚点事件 payload 带 n_grades_seen / run_id，可被 rebuild；
5. 独立命令脚本结构 + --help 冒烟。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]

from qledger import events as flow_events
from qledger.event_log import create_event_log
from qagents.l7_agent_evolution.reflect_gate import (
    ReflectGateDecision,
    reflect_gate_decision,
    record_reflect_completed,
    last_reflect_anchor,
)


def _grades(n):
    return [object()] * n


def _event(n_seen, run_id="r1"):
    """合成锚点（dict 形态，覆盖 Mapping 分支）。"""
    return {
        "event_type": flow_events.L7_REFLECT_COMPLETED,
        "payload": {"n_grades_seen": n_seen, "run_id": run_id,
                    "n_proposals": 1},
    }


# --- 1. 无锚点：首次门槛 ---

def test_first_reflect_below_threshold_skips():
    d = reflect_gate_decision(
        skill_graded_events=_grades(89), reflect_events=[], threshold=90)
    assert isinstance(d, ReflectGateDecision)
    assert d.should_reflect is False
    assert d.n_grades_now == 89 and d.n_grades_seen == 0 and d.n_new == 89
    assert "门槛" in d.reason


def test_first_reflect_at_threshold_triggers():
    d = reflect_gate_decision(
        skill_graded_events=_grades(90), reflect_events=[], threshold=90)
    assert d.should_reflect is True
    assert d.n_new == 90


# --- 2. 有锚点：新增条数（轮次不再是触发源） ---

def test_anchor_new_below_threshold_skips_even_with_many_rounds():
    """负向对照：round_idx 再大也只看新增条数。"""
    d = reflect_gate_decision(
        skill_graded_events=_grades(100),  # 累计 100，但锚点已见 95
        reflect_events=[_event(95)],
        threshold=10,  # 新增 5 < 10
    )
    assert d.should_reflect is False
    assert d.n_new == 5
    assert d.n_grades_seen == 95


def test_anchor_new_at_threshold_triggers():
    d = reflect_gate_decision(
        skill_graded_events=_grades(105), reflect_events=[_event(95)],
        threshold=10)
    assert d.should_reflect is True
    assert d.n_new == 10


def test_latest_anchor_wins_replay():
    """多锚点取最近一次（replay 后游标推进）。"""
    d = reflect_gate_decision(
        skill_graded_events=_grades(200),
        reflect_events=[_event(50, "r1"), _event(180, "r2")],
        threshold=15)
    assert d.n_grades_seen == 180  # 取最后一个锚点
    assert d.n_new == 20
    assert d.should_reflect is True


def test_threshold_must_be_positive():
    try:
        reflect_gate_decision(skill_graded_events=[], reflect_events=[],
                              threshold=0)
    except ValueError:
        pass
    else:
        raise AssertionError("threshold=0 必须被拒绝")


# --- 3/4. 锚点写入与重建 ---

def test_record_anchor_writes_rebuildable_event(tmp_path):
    log = create_event_log(str(tmp_path / "e.db"))
    record_reflect_completed(log, n_grades_seen=90, run_id="run-x",
                             n_proposals=2)
    anchors = log.query(flow_events.L7_REFLECT_COMPLETED)
    assert len(anchors) == 1
    assert anchors[0].payload["n_grades_seen"] == 90
    assert anchors[0].payload["n_proposals"] == 2
    assert last_reflect_anchor(anchors)["n_grades_seen"] == 90

    # 写入后门槛按游标推进：再攒 8 条不足 10 → 不触发
    d = reflect_gate_decision(
        skill_graded_events=_grades(98), reflect_events=anchors, threshold=10)
    assert d.should_reflect is False
    assert d.n_new == 8


# --- 5. 独立命令脚本结构 ---

def test_l7_reflect_script_structure_and_help():
    script = ROOT / "scripts" / "run_l7_reflect.py"
    assert script.exists()
    src = script.read_text(encoding="utf-8")
    assert "def main(" in src and "__main__" in src
    proc = subprocess.run(
        [sys.executable, str(script), "--help"],
        capture_output=True, text=True, timeout=60, cwd=str(ROOT),
    )
    assert proc.returncode == 0, proc.stderr[-300:]
    assert "usage:" in (proc.stdout + proc.stderr).lower()


def test_l7_reflect_real_loads_dotenv_before_build_llm(tmp_path, monkeypatch):
    """--real 必须先加载 .env 再建 LLM，否则 provider 回落无密钥 openai。"""
    import importlib.util

    script = ROOT / "scripts" / "run_l7_reflect.py"
    spec = importlib.util.spec_from_file_location("l7_reflect_under_test", script)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    log = create_event_log(str(tmp_path / "e.db"))
    log.append("skill_graded", {"fid": "f1", "skill_score": 0.5})

    order = []
    monkeypatch.setattr(mod, "_load_env", lambda p: order.append(("env", p)))

    class _Stop(Exception):
        pass

    def _fake_build_llm(*a, **kw):
        order.append(("llm", kw.get("real")))
        raise _Stop()

    monkeypatch.setattr(mod, "build_llm", _fake_build_llm)
    try:
        mod.main(["--event-log", str(tmp_path / "e.db"),
                  "--threshold", "1", "--real"])
    except _Stop:
        pass  # 期望在 build_llm 处中断，不调用真实 LLM

    assert len(order) == 2, order
    assert order[0][0] == "env" and str(order[0][1]).endswith(".env")
    assert order[1] == ("llm", True)
