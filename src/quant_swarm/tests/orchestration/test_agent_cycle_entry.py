"""链 B 生产入口断言：run_agent_cycle 真跑 12 步 Saga（非链 A 模板桩）。

负向对照：① 真机模式无密钥必须显式拒绝（不静默降级为桩）；② STUB 声明
不得夹带真机 provider；③ agent 网络 / N 计数 / 12 步缺一不可。
"""
from __future__ import annotations

import os
import sqlite3

import pytest

from quant_swarm.core.runmode import RunMode, RuntimeMode, ModeViolationError
from quant_swarm.main_tier.l2_agents.llm_client import StubLLMClient
from quant_swarm.orchestration.orchestrator import Orchestrator
from quant_swarm.orchestration.run_single_round import run_single_round


def _event_types(path: str):
    con = sqlite3.connect(path)
    try:
        from collections import Counter
        return Counter(r[0] for r in con.execute("select event_type from events"))
    finally:
        con.close()


def _panel():
    import numpy as np
    from quant_panel import Panel
    rng = np.random.default_rng(7)
    T, A = 120, 10
    fields = {
        k: rng.normal(0, 0.01, (T, A))
        for k in ("returns", "close", "volume", "turnover",
                  "pe_ratio", "market_cap")
    }
    return Panel(fields=fields, dates=[str(i) for i in range(T)],
                 assets=[f"a{i}" for i in range(A)],
                 contract_hash="agent-cycle-test", artifact_id="synthetic-local")


def _run_stub(tmp_path):
    from quant_swarm.core.llm import create_llm_client
    from quant_swarm.core.event_log import SqliteEventLog
    from quant_panel import Provenance

    panel = _panel()
    panel.provenance = Provenance.PUBLISHED
    db = str(tmp_path / "events.db")
    log = SqliteEventLog(db)
    llm = create_llm_client(
        event_log=log,
        mode=RuntimeMode(mode=RunMode.STUB, note="test-stub"),
        stub_backend=StubLLMClient("stub", seed=1),
        snapshot_store=None,
    )
    orch = Orchestrator(event_log=log, llm=llm, panel=panel)
    result = run_single_round(1, orch, gate=None, event_log=log,
                              total_budget=2)
    return result, _event_types(db)


def test_stub_entry_runs_full_12_step_saga(tmp_path):
    """正向：STUB 入口真跑 12 步 Saga，每步 STARTED+COMPLETED 各一次。"""
    result, types = _run_stub(tmp_path)
    assert types["saga_step_started"] == 12
    assert types["saga_step_completed"] == 12
    assert result is not None


def test_stub_entry_runs_real_agent_network(tmp_path):
    """正向：agent 网络真跑（hop/trace），不是链 A 的固定模板。"""
    _, types = _run_stub(tmp_path)
    assert types["agent_hop_completed"] > 0
    assert types["agent_trace"] > 0


def test_stub_entry_n_system_derived(tmp_path):
    """正向：N 由系统派生并真实落 trial 事件（STUB 产物不计 promotion）。"""
    result, types = _run_stub(tmp_path)
    assert types["trial_recorded"] > 0
    n = result["gov"].get_trial_n(result["batch_id"])
    assert isinstance(n, int) and n > 0
    assert result.get("promoted", []) == [], "STUB 世界产物不得晋升"


def test_stub_mode_explicitly_recorded(tmp_path):
    """正向：显式双态写 run_mode_entered 事件（禁止隐式混用）。"""
    _, types = _run_stub(tmp_path)
    assert types["run_mode_entered"] >= 1


def test_real_mode_without_keys_is_rejected(tmp_path, monkeypatch):
    """负向：REAL 无密钥必须显式拒绝，不静默降级为桩。"""
    from quant_swarm.core.llm import create_llm_client
    from quant_swarm.core.event_log import SqliteEventLog

    log = SqliteEventLog(str(tmp_path / "real.db"))
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    for k in list(os.environ):
        if k.endswith("_API_KEY"):
            monkeypatch.delenv(k, raising=False)
    runtime = RuntimeMode(mode=RunMode.REAL, providers=frozenset(),
                          require_real_deps=True, note="neg-real")
    with pytest.raises(Exception):
        create_llm_client(event_log=log, mode=runtime,
                          real_deps_ready=False)


def test_stub_mode_rejects_real_provider(tmp_path):
    """负向：STUB 世界声明真机 provider 确定性抛错。"""
    with pytest.raises(ModeViolationError):
        RuntimeMode(mode=RunMode.STUB, providers=frozenset({"openai"}))
