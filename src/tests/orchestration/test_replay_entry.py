"""Q84 链 B 恢复入口自动注入断言（可失败断言 + 负向对照）。

用 run_agent_cycle 的真实装配（build_llm + Orchestrator + 12 步 Saga），验证：
- mode=off（默认）：事件流零 _effect —— 负向对照，链 B 真跑行为不变；
- mode=RESUME 首跑：LLM / trial 事件带 _effect（recording 闭环前提）；
- 同 run_id 二次跑：命中读回，llm_call_completed / trial_recorded 不重复，
  写 effect_replayed，无 llm_call_redo；
- READ_ONLY 无 --resume-run-id 显式拒绝（无源 run 不静默新建）。

注意：STUB 产物不计 N / 不晋升的纪律不变；这里关注的是 Effect 记账幂等，
不是研究结论本身。
"""
from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[3]
_ENTRY = _ROOT / "scripts" / "run_agent_cycle.py"


def _db_stats(db: Path) -> dict:
    con = sqlite3.connect(str(db))
    try:
        rows = con.execute("SELECT event_type, payload FROM events").fetchall()
    finally:
        con.close()
    types = Counter(et for et, _ in rows)
    effect_kinds = Counter()
    for _, pl in rows:
        p = json.loads(pl)
        if "_effect" in p:
            effect_kinds[p["_effect"].get("kind")] += 1
    return {
        "total": len(rows), "types": types, "effect_kinds": effect_kinds,
    }


def _run(db: Path, *, mode: str = "off", run_id: str | None = None,
         seed: int = 7) -> subprocess.CompletedProcess:
    cmd = [
        sys.executable, str(_ENTRY), "--synthetic", "--rounds", "1",
        "--event-log", str(db), "--replay-mode", mode,
        "--stub-seed", str(seed),
    ]
    if run_id:
        cmd += ["--resume-run-id", run_id]
    return subprocess.run(cmd, capture_output=True, text=True, cwd=str(_ROOT))


def _extract_run_id(stdout: str) -> str:
    for line in stdout.splitlines():
        if line.startswith("run_id:"):
            return line.split()[1]
    raise AssertionError(f"stdout 无 run_id 行：{stdout[:300]}")


def test_off_mode_records_no_effect(tmp_path):
    """负向对照：默认 off 模式事件流零 _effect（链 B 真跑零行为变更）。"""
    db = tmp_path / "off.db"
    r = _run(db, mode="off")
    assert r.returncode == 0, r.stderr
    stats = _db_stats(db)
    assert stats["effect_kinds"] == {}, "off 模式不得写任何 _effect"
    assert stats["types"]["effect_replayed"] == 0


def test_resume_first_run_records_effects(tmp_path):
    """正向：RESUME 首跑把 LLM + trial 落 _effect（recording 闭环）。"""
    db = tmp_path / "resume.db"
    r = _run(db, mode="RESUME")
    assert r.returncode == 0, r.stderr
    _extract_run_id(r.stdout)
    stats = _db_stats(db)
    assert stats["effect_kinds"].get("LLM", 0) > 0
    assert stats["effect_kinds"].get("STATE_WRITE", 0) > 0
    assert stats["types"]["llm_call_completed"] > 0
    assert stats["types"]["trial_recorded"] > 0


def test_resume_replay_reads_back_without_duplicate(tmp_path):
    """正向：同 run_id 恢复命中读回，不重复计费/记账，无 REDO。"""
    db = tmp_path / "resume.db"
    r1 = _run(db, mode="RESUME")
    assert r1.returncode == 0, r1.stderr
    run_id = _extract_run_id(r1.stdout)
    before = _db_stats(db)

    r2 = _run(db, mode="RESUME", run_id=run_id)
    assert r2.returncode == 0, r2.stderr
    # 恢复装配打印的 effect 数应等于首跑落盘数（同源 fold）。
    expected = sum(before["effect_kinds"].values())
    assert f"已落 effect={expected}" in r2.stdout, r2.stdout[:400]
    after = _db_stats(db)

    # 关键幂等断言：首跑已落的 LLM / trial 事件数不因恢复而增加。
    assert after["types"]["llm_call_completed"] == \
        before["types"]["llm_call_completed"]
    assert after["types"]["trial_recorded"] == \
        before["types"]["trial_recorded"]
    # 命中读回写 EFFECT_REPLAYED，且不触发未命中重做窗口。
    assert after["types"]["effect_replayed"] > 0
    assert after["types"]["llm_call_redo"] == 0
    # run_id 未被新建：恢复前后 run_id 声明条数不变（enter_research_mode 幂等）。
    assert after["types"]["research_mode_entered"] == \
        before["types"]["research_mode_entered"]


def test_read_only_without_source_run_is_rejected(tmp_path):
    """负向：READ_ONLY 无 --resume-run-id 显式拒绝，不静默新建 run。"""
    db = tmp_path / "ro.db"
    r = _run(db, mode="READ_ONLY")
    assert r.returncode != 0
    assert "--resume-run-id" in (r.stderr + r.stdout)


def test_read_only_full_cycle_appends_zero_events(tmp_path):
    """Q87 正向：READ_ONLY 跑完整 12 步 Saga，事件流零追加（写屏障）。

    此前（Q84 边界）只有四类受管 Effect 零 append，agent_trace / llm_call_*
    / narrative_* / skill_graded 等组件事件仍落库；本断言是边界闭合的铁证。
    """
    db = tmp_path / "ro_zero.db"
    r1 = _run(db, mode="RESUME")
    assert r1.returncode == 0, r1.stderr
    run_id = _extract_run_id(r1.stdout)
    before = _db_stats(db)
    assert before["total"] > 0

    r2 = _run(db, mode="READ_ONLY", run_id=run_id)
    assert r2.returncode == 0, r2.stderr
    after = _db_stats(db)
    assert after["total"] == before["total"], (
        f"READ_ONLY 追加了 {after['total'] - before['total']} 条事件："
        f"{after['types']}")
    assert after["types"] == before["types"], "任一事件类型都不得新增"

