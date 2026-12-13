"""Q61 run_min_kernel effect 级续跑集成断言（真实内核，含负向对照）。"""
from __future__ import annotations

import pytest

from quant_panel import ResearchMode

from quant_swarm.core import events as ev
from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.core.replay import ExecutionJournal
from quant_swarm.core.run_identity import RunIdentity
from quant_swarm.orchestration.run_min_kernel import run_min_kernel


def _run(kernel_log, panel, run_id, *, journal=None):
    ident = RunIdentity.create(ResearchMode.FORMAL, run_id=run_id,
                               data_fingerprint="synth-fp")
    return run_min_kernel(panel, verbose=False, mode=ResearchMode.FORMAL,
                          event_log=kernel_log, identity=ident,
                          journal=journal)


def test_min_kernel_journal_first_run_has_snapshot(fused_panel, tmp_path):
    """首跑落 EXEC_STEP_SNAPSHOT，内核真跑了 MINIMAL_KERNEL_ROUND。"""
    log = SqliteEventLog(str(tmp_path / "e1.db"))
    j = ExecutionJournal(log, run_id="mk-1")
    result = _run(log, fused_panel, "mk-1", journal=j)
    assert result["replayed"] is False
    assert result["gov"] is not None
    assert result["kernel_result"].n_tested > 0
    types = [e.event_type for e in log.get_events()]
    assert ev.EXEC_STEP_SNAPSHOT in types
    assert ev.MINIMAL_KERNEL_ROUND in types


def test_min_kernel_resume_reads_back_without_rerunning(
        fused_panel, tmp_path):
    """同 run_id 续跑：读回摘要、不重跑内核（无第二条 MINIMAL_KERNEL_ROUND）。"""
    log = SqliteEventLog(str(tmp_path / "e2.db"))
    j1 = ExecutionJournal(log, run_id="mk-2")
    first = _run(log, fused_panel, "mk-2", journal=j1)
    first_rounds = sum(1 for e in log.get_events()
                       if e.event_type == ev.MINIMAL_KERNEL_ROUND)

    # 新进程重启模拟：同事件库、同 run_id、全新 journal（state 从事件流重建）
    j2 = ExecutionJournal(log, run_id="mk-2")
    second = _run(log, fused_panel, "mk-2", journal=j2)
    assert second["replayed"] is True
    assert second["gov"] is None, "读回视图不重跑 governance"
    first_d = first["kernel_result"].to_dict()
    second_d = second["kernel_result"].to_dict()
    for k in ("round_idx", "n_tested", "n_admitted", "portfolio_sharpe",
              "portfolio_mdd", "portfolio_total", "admitted_codes"):
        assert second_d[k] == first_d[k], f"读回摘要字段 {k} 应一致"
    assert second["candidates"] == first["candidates"]

    after = log.get_events()
    assert sum(1 for e in after
               if e.event_type == ev.MINIMAL_KERNEL_ROUND) == first_rounds, \
        "续跑不得重复执行内核"
    assert any(e.event_type == ev.EXEC_STEP_REPLAYED for e in after)


def test_min_kernel_data_change_forces_new_key(fused_panel, tmp_path):
    """负向对照：换 artifact_id（数据变了）→ 内容寻址键变，重新跑内核。"""
    log = SqliteEventLog(str(tmp_path / "e3.db"))
    j = ExecutionJournal(log, run_id="mk-3")
    _run(log, fused_panel, "mk-3", journal=j)

    # 篡改 panel 身份模拟数据变更（不改事件库）
    class _ChangedPanel:
        def __init__(self, inner):
            self._inner = inner
            self.artifact_id = inner.artifact_id + "-changed"

        def __getattr__(self, name):
            return getattr(self._inner, name)

    changed = _ChangedPanel(fused_panel)
    ident = RunIdentity.create(ResearchMode.FORMAL, run_id="mk-3",
                               data_fingerprint="synth-fp")
    j2 = ExecutionJournal(log, run_id="mk-3")
    result = run_min_kernel(changed, verbose=False, mode=ResearchMode.FORMAL,
                            event_log=log, identity=ident, journal=j2)
    assert result["replayed"] is False, "数据身份变了必须重新计算"
