"""Q40 顶层 run 身份重构（可失败断言 + 负向对照）。

不变量：
1. 一次顶层 run 一个稳定 run_id，不依赖事件 id/content_hash；
2. 一次 full run 三次 kernel 入口只写一条 RESEARCH_MODE_ENTERED（幂等）；
3. 声明含窗口/数据指纹/过滤口径，provenance 由 mode 派生；
4. run_id 进 scope（哈希链），可按 scope 查询；
5. 负向：mode 不一致显式拒绝、空 run_id 拒绝、旧路径行为不变。
"""
from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from quant_panel import Panel, Provenance, ResearchMode, ResearchModeViolation

from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.core.events import RESEARCH_MODE_ENTERED
from quant_swarm.core.research_mode import enter_research_mode
from quant_swarm.core.run_identity import RunIdentity


def _panel(artifact_id: str = "v-test123") -> Panel:
    return Panel(
        fields={"returns": np.ones((3, 2))},
        dates=["d1", "d2", "d3"], assets=["a", "b"],
        contract_hash="contract-h", artifact_id=artifact_id,
    )


# ---------------------------------------------------------------------------
# 1. RunIdentity 值对象
# ---------------------------------------------------------------------------
def test_identity_has_stable_run_id_and_scope():
    identity = RunIdentity.create(ResearchMode.FORMAL)
    assert identity.run_id
    assert len(identity.run_id) == 32  # uuid4 hex
    assert identity.scope() == {"run_id": identity.run_id}
    pinned = RunIdentity.create(ResearchMode.FORMAL, run_id="fixed-run")
    assert pinned.run_id == "fixed-run"


def test_identity_fingerprint_drifts_with_all_dimensions():
    base = RunIdentity.create(ResearchMode.FORMAL, data_fingerprint="v-a")
    variants = [
        RunIdentity.create(ResearchMode.EXPLORATORY, data_fingerprint="v-a"),
        RunIdentity.create(ResearchMode.FORMAL, data_fingerprint="v-b"),
        RunIdentity.create(ResearchMode.FORMAL, data_fingerprint="v-a",
                           window_start="2025-01-01"),
        RunIdentity.create(ResearchMode.FORMAL, data_fingerprint="v-a",
                           drop_st=False),
        RunIdentity.create(ResearchMode.FORMAL, data_fingerprint="v-a",
                           builder_version="builder-2"),
    ]
    assert base.identity_fingerprint() not in {
        v.identity_fingerprint() for v in variants
    }


def test_identity_fingerprint_is_stable_for_same_values():
    a = RunIdentity.create(ResearchMode.FORMAL, run_id="r", note="n",
                           data_fingerprint="v-a")
    b = RunIdentity.create(ResearchMode.FORMAL, run_id="r", note="n",
                           data_fingerprint="v-a")
    assert a.identity_fingerprint() == b.identity_fingerprint()


def test_provenance_derived_from_mode_not_stored():
    formal = RunIdentity.create(ResearchMode.FORMAL)
    exploratory = RunIdentity.create(ResearchMode.EXPLORATORY)
    assert formal.provenance == Provenance.PUBLISHED.value
    assert exploratory.provenance == Provenance.EXPLORATORY.value
    assert "provenance" in formal.to_dict()


def test_empty_run_id_rejected():
    """负向对照：顶层身份不得无 id。"""
    with pytest.raises(ValueError, match="run_id"):
        RunIdentity(run_id="", mode=ResearchMode.FORMAL)


def test_bare_string_mode_rejected():
    """负向对照：禁止裸字符串隐式切换统计身份。"""
    with pytest.raises(ResearchModeViolation):
        RunIdentity.create("formal")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 2. 一次顶层 run 一条声明（幂等）
# ---------------------------------------------------------------------------
def test_full_run_kernel_reentry_writes_one_declaration(tmp_path):
    """full run 三次 kernel 入口共用身份 → 只有一条声明。"""
    log = SqliteEventLog(str(tmp_path / "events.db"))
    panel = _panel()
    identity = RunIdentity.create(
        ResearchMode.FORMAL, window_start="2025-01-01",
        window_end="2025-12-31", data_fingerprint="v-test123",
    )
    for entry in ("run_min_kernel", "run_shadow", "run_ablation"):
        enter_research_mode(ResearchMode.FORMAL, panel, log, entry,
                            identity=identity)

    declared = log.query(RESEARCH_MODE_ENTERED)
    assert len(declared) == 1
    payload = declared[0].payload
    assert payload["entry"] == "run_min_kernel"  # 首次声明的入口
    assert payload["run_id"] == identity.run_id
    assert payload["window_start"] == "2025-01-01"
    assert payload["window_end"] == "2025-12-31"
    assert payload["data_fingerprint"] == "v-test123"


def test_declaration_is_queryable_by_scope(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.db"))
    panel = _panel()
    a = RunIdentity.create(ResearchMode.FORMAL, run_id="run-a")
    b = RunIdentity.create(ResearchMode.FORMAL, run_id="run-b")
    enter_research_mode(ResearchMode.FORMAL, panel, log, "kernel", identity=a)
    enter_research_mode(ResearchMode.FORMAL, panel, log, "kernel", identity=b)

    assert len(log.query(RESEARCH_MODE_ENTERED, scope=a.scope())) == 1
    assert log.query(RESEARCH_MODE_ENTERED,
                     scope=a.scope())[0].payload["run_id"] == "run-a"
    assert log.query(RESEARCH_MODE_ENTERED,
                     scope={"run_id": "missing"}) == []


def test_run_full_propagates_identity_to_all_entries(monkeypatch, tmp_path):
    """集成：run_full 把同一 identity 下传三条子链路，声明仍只有一条。"""
    from quant_swarm import orchestration as orch

    seen = []
    import importlib
    full_module = importlib.import_module(
        "quant_swarm.orchestration.run_full")

    # Q55：fake 返回合法摘要（喂给 _progress 守卫），同时叠加声明下传断言。
    def wrap(entry):
        def run(panel, *, mode, event_log, identity=None, **kwargs):
            seen.append((entry, identity))
            enter_research_mode(mode, panel, event_log, entry, identity=identity)
            if entry == "kernel":
                kr = SimpleNamespace(
                    n_tested=50, n_admitted=42,
                    portfolio=SimpleNamespace(net_sharpe=1.5, max_drawdown=0.1))
                return {"panel": panel, "kernel_result": kr}
            if entry == "shadow":
                agg = SimpleNamespace(
                    n_total=10, n_flagged=2, flag_rate=0.2, mean_metric=0.3)
                return {"panel": panel, "shadow_aggregate": agg}
            baseline = SimpleNamespace(
                to_dict=lambda: {"overall_sharpe_mean": 1.2})
            rpt = SimpleNamespace(final_states={"L1": "active"},
                                  baseline=baseline)
            return {"panel": panel, "report": rpt}
        return run

    for attr, label in (("run_min_kernel", "kernel"),
                        ("run_shadow", "shadow"),
                        ("run_ablation", "ablation")):
        monkeypatch.setattr(full_module, attr, wrap(label))

    log = SqliteEventLog(str(tmp_path / "events.db"))
    identity = RunIdentity.create(ResearchMode.FORMAL, run_id="run-full-1")
    result = orch.run_full(_panel(), mode=ResearchMode.FORMAL,
                           event_log=log, identity=identity)

    assert [name for name, _ in seen] == ["kernel", "shadow", "ablation"]
    assert all(ident is identity for _, ident in seen)
    assert result["run_id"] == "run-full-1"
    assert len(log.query(RESEARCH_MODE_ENTERED)) == 1


def test_declaration_enters_hash_chain(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.db"))
    identity = RunIdentity.create(ResearchMode.FORMAL, run_id="run-chain")
    enter_research_mode(ResearchMode.FORMAL, _panel(), log, "kernel",
                        identity=identity)
    assert log.verify_chain() == []
    event = log.query(RESEARCH_MODE_ENTERED)[0]
    assert event.content_hash
    assert event.scope["run_id"] == "run-chain"


def test_legacy_path_without_identity_keeps_old_behavior(tmp_path):
    """不传 identity 保持旧行为：每次入口一条、无 scope（向后兼容）。"""
    log = SqliteEventLog(str(tmp_path / "events.db"))
    panel = _panel()
    enter_research_mode(ResearchMode.FORMAL, panel, log, "kernel")
    enter_research_mode(ResearchMode.FORMAL, panel, log, "shadow")
    declared = log.query(RESEARCH_MODE_ENTERED)
    assert len(declared) == 2
    assert declared[0].scope == {}


def test_mismatched_mode_rejected_even_if_same_run_id(tmp_path):
    """负向对照：同一 run_id 不得混用正式态/探索态声明。"""
    log = SqliteEventLog(str(tmp_path / "events.db"))
    identity = RunIdentity.create(ResearchMode.FORMAL, run_id="run-mix")
    with pytest.raises(ResearchModeViolation, match="不一致"):
        enter_research_mode(ResearchMode.EXPLORATORY, _panel(), log,
                            "kernel", identity=identity)


def test_exploratory_identity_provenance_derived(tmp_path):
    """探索态声明的 provenance 由 mode 派生，不取 panel。"""
    log = SqliteEventLog(str(tmp_path / "events.db"))
    identity = RunIdentity.create(ResearchMode.EXPLORATORY, run_id="run-exp")
    enter_research_mode(ResearchMode.EXPLORATORY, _panel(), log, "kernel",
                        identity=identity)
    payload = log.query(RESEARCH_MODE_ENTERED)[0].payload
    assert payload["provenance"] == Provenance.EXPLORATORY.value


# ---------------------------------------------------------------------------
# Q49：run_full 接线——阶段完成落事件流 + 续跑跳过已完成阶段
# ---------------------------------------------------------------------------
def _fake_full_entries(monkeypatch, seen):
    import importlib
    full = importlib.import_module("quant_swarm.orchestration.run_full")

    def fake(name):
        def run(panel, *, mode, event_log, identity=None, **kwargs):
            seen.append(name)
            # Q55：返回带合法摘要的结果，喂给 run_full 的 _progress 守卫。
            if name == "kernel":
                kr = SimpleNamespace(
                    n_tested=50, n_admitted=42,
                    portfolio=SimpleNamespace(net_sharpe=1.5, max_drawdown=0.1))
                return {"panel": panel, "kernel_result": kr}
            if name == "shadow":
                agg = SimpleNamespace(
                    n_total=10, n_flagged=2, flag_rate=0.2, mean_metric=0.3)
                return {"panel": panel, "shadow_aggregate": agg}
            baseline = SimpleNamespace(
                to_dict=lambda: {"overall_sharpe_mean": 1.2})
            rpt = SimpleNamespace(
                final_states={"L1": "active"}, baseline=baseline)
            return {"panel": panel, "report": rpt}
        return run

    for attr, label in (("run_min_kernel", "kernel"),
                        ("run_shadow", "shadow"),
                        ("run_ablation", "ablation")):
        monkeypatch.setattr(full, attr, fake(label))


def test_run_full_writes_phase_events(monkeypatch, tmp_path):
    """run_full 默认路径：MINE/GRADE/PROMOTE 阶段完成落事件流。"""
    from quant_swarm import orchestration as orch
    from quant_swarm.core.events import (
        RUN_PHASE_COMPLETED, RUN_PHASE_STARTED,
    )
    from quant_swarm.core.ops.run_lifecycle import RunPhase

    seen = []
    _fake_full_entries(monkeypatch, seen)
    log = SqliteEventLog(str(tmp_path / "events.db"))
    identity = RunIdentity.create(ResearchMode.FORMAL, run_id="run-phase-1")
    orch.run_full(_panel(), mode=ResearchMode.FORMAL,
                  event_log=log, identity=identity)

    assert seen == ["kernel", "shadow", "ablation"]
    starts = log.query(RUN_PHASE_STARTED, scope=identity.scope())
    assert len(starts) == 1
    assert starts[0].payload["phase"] == RunPhase.MINE.value
    done = [e.payload["phase"] for e in
            log.query(RUN_PHASE_COMPLETED, scope=identity.scope())]
    assert done == [RunPhase.MINE.value, RunPhase.GRADE.value,
                    RunPhase.PROMOTE.value]


def test_run_full_resume_skips_completed_phases(monkeypatch, tmp_path):
    """续跑：COLD_START/INGEST/MINE 已完成 → 只跑 shadow/ablation。"""
    from quant_swarm import orchestration as orch
    from quant_swarm.core.ops.run_lifecycle import (
        PRODUCTION_STAGES, RunCheckpoint, RunPhase, RunRecovery,
    )

    seen = []
    _fake_full_entries(monkeypatch, seen)
    log = SqliteEventLog(str(tmp_path / "events.db"))
    identity = RunIdentity.create(ResearchMode.FORMAL, run_id="run-phase-r")
    # 模拟组合根已标 COLD_START/INGEST，kernel 阶段也已完成
    cp = RunCheckpoint(log, identity.run_id, stages=PRODUCTION_STAGES)
    cp.start()
    cp.mark_completed(RunPhase.COLD_START)
    cp.mark_completed(RunPhase.INGEST)
    cp.mark_completed(RunPhase.MINE)
    recovered = RunRecovery(log, stages=PRODUCTION_STAGES).recover(identity.run_id)
    resumed = RunCheckpoint.resume(log, recovered, stages=PRODUCTION_STAGES)

    orch.run_full(_panel(), mode=ResearchMode.FORMAL, event_log=log,
                  identity=identity, checkpoint=resumed)

    assert seen == ["shadow", "ablation"]  # kernel 阶段被跳过
    final = RunRecovery(log, stages=PRODUCTION_STAGES).recover(identity.run_id)
    assert final.completed_phases == {
        RunPhase.COLD_START, RunPhase.INGEST,
        RunPhase.MINE, RunPhase.GRADE, RunPhase.PROMOTE,
    }


def test_readonly_rebuild_recovers_phase_result_summaries(monkeypatch, tmp_path):
    """Q55 只读重建：三阶段结果摘要随完成事件落流，recover 可只读带出。

    不重跑任何阶段，仅从事件流重建 —— 这是「被跳过阶段结果怎么查」的闭合：
    `RunRecovery.recover().progress` 直接给摘要，不必再按时间窗猜归属。
    """
    from quant_swarm import orchestration as orch
    from quant_swarm.core.ops.run_lifecycle import RunCheckpoint, RunRecovery

    seen = []
    _fake_full_entries(monkeypatch, seen)
    log = SqliteEventLog(str(tmp_path / "events.db"))
    identity = RunIdentity.create(ResearchMode.FORMAL, run_id="run-readonly")
    orch.run_full(_panel(), mode=ResearchMode.FORMAL, event_log=log,
                  identity=identity)

    # 只读重建：不调用任何 run_* 入口，仅 recover 事件流
    rec = RunRecovery(log).recover(identity.run_id)
    mine = rec.progress["mine"]["result"]
    assert mine["n_tested"] == 50 and mine["n_admitted"] == 42
    assert mine["portfolio_sharpe"] == 1.5
    assert rec.progress["grade"]["result"]["flag_rate"] == 0.2
    assert rec.progress["promote"]["result"]["final_states"] == {"L1": "active"}
    assert all(rec.progress[p]["status"] == "completed"
               for p in ("mine", "grade", "promote"))

    # 摘要带 run_id scope（进哈希链，可按 run 精确查，不再靠时间窗）
    done = log.query("run_phase_completed", scope={"run_id": identity.run_id})
    assert len(done) == 3
    assert all("progress" in e.payload for e in done)


def test_resume_keeps_prior_summaries_and_adds_new(monkeypatch, tmp_path):
    """Q55 断点续跑：跳过阶段摘要保留，续跑阶段摘要落流，无重复写。"""
    from quant_swarm import orchestration as orch
    from quant_swarm.core.ops.run_lifecycle import (
        PRODUCTION_STAGES, RunCheckpoint, RunPhase, RunRecovery,
    )

    seen = []
    _fake_full_entries(monkeypatch, seen)
    log = SqliteEventLog(str(tmp_path / "events.db"))
    identity = RunIdentity.create(ResearchMode.FORMAL, run_id="run-resume-q55")
    cp = RunCheckpoint(log, identity.run_id, stages=PRODUCTION_STAGES)
    cp.start()
    cp.mark_completed(RunPhase.COLD_START)
    cp.mark_completed(RunPhase.INGEST)
    # 前序阶段带旧摘要（模拟崩在 MINE 前，kernel 摘要已落）
    cp.mark_completed(RunPhase.MINE, progress={
        "phase": "mine", "status": "completed",
        "result": {"n_tested": 50, "n_admitted": 42}})
    resumed = RunCheckpoint.resume(
        log, RunRecovery(log, stages=PRODUCTION_STAGES).recover(identity.run_id),
        stages=PRODUCTION_STAGES)
    orch.run_full(_panel(), mode=ResearchMode.FORMAL, event_log=log,
                  identity=identity, checkpoint=resumed)

    assert seen == ["shadow", "ablation"]
    final = RunRecovery(log, stages=PRODUCTION_STAGES).recover(identity.run_id)
    # 前序摘要未丢，新阶段摘要已落
    assert final.progress["mine"]["result"]["n_admitted"] == 42
    assert final.progress["grade"]["result"]["flag_rate"] == 0.2
    assert final.progress["promote"]["result"]["final_states"] == {"L1": "active"}
    # MINE 完成事件只有 1 条（未重放）
    done = log.query("run_phase_completed", scope={"run_id": identity.run_id})
    assert sum(e.payload["phase"] == "mine" for e in done) == 1


def test_progress_summary_rejects_unserializable(monkeypatch, tmp_path):
    """负向对照：结果摘要塞进不可序列化对象 → 显式拒绝，不静默丢弃。"""
    from quant_swarm import orchestration as orch
    import importlib

    full = importlib.import_module("quant_swarm.orchestration.run_full")

    def bad_kernel(panel, *, mode, event_log, identity=None, **kwargs):
        seen.append("kernel")
        return {"panel": panel,
                "kernel_result": SimpleNamespace(
                    n_tested=object(),  # 不可 JSON 序列化
                    n_admitted=1,
                    portfolio=SimpleNamespace(net_sharpe=1.0, max_drawdown=0.1))}

    seen = []
    monkeypatch.setattr(full, "run_min_kernel", bad_kernel)
    log = SqliteEventLog(str(tmp_path / "events.db"))
    identity = RunIdentity.create(ResearchMode.FORMAL, run_id="run-bad-summary")
    with pytest.raises(RuntimeError, match="摘要构造失败"):
        orch.run_full(_panel(), mode=ResearchMode.FORMAL, event_log=log,
                      identity=identity)
    assert seen == ["kernel"]  # 阶段已跑，但摘要拒收 → 不写完成事件
    assert not log.query("run_phase_completed", scope={"run_id": identity.run_id})


def test_run_full_rejects_checkpoint_run_id_mismatch(tmp_path):
    """负向对照：恢复点 run_id 与身份不一致 → 拒绝。"""
    from quant_swarm import orchestration as orch
    from quant_swarm.core.ops.run_lifecycle import RunCheckpoint

    log = SqliteEventLog(str(tmp_path / "events.db"))
    identity = RunIdentity.create(ResearchMode.FORMAL, run_id="run-right")
    cp = RunCheckpoint(log, "run-wrong")
    with pytest.raises(ValueError, match="恢复点 run_id 与顶层身份不一致"):
        orch.run_full(_panel(), mode=ResearchMode.FORMAL, event_log=log,
                      identity=identity, checkpoint=cp)
