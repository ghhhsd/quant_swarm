"""v5.8 架构目标 P0/P1/P2 可失败断言（含负向对照）。

P0：Session 跨轮延续 + 记忆真正回流进 prompt（此前只写不读）。
P1：EventLog 检查点 + 增量投影（此前每次重启全量 rebuild）。
P2：命名正名——"蜂群协同" → "受治理多智能体协作"。
"""
from pathlib import Path

import numpy as np
import pytest

from quant_swarm.core.context.assembler import ContextAssembler, ContextBlock
from quant_swarm.core.event_log import CheckpointError, SqliteEventLog
from quant_swarm.core.llm import create_llm_client
from quant_swarm.core.session.manager import SessionManager
from quant_swarm.main_tier.l0_governance import GovernanceLayer  # noqa: F401 - 兼容既有夹具
from quant_swarm.main_tier.l2_agents.base_agent import BaseAgent
from quant_swarm.main_tier.l2_agents.llm_client import StubLLMClient
from quant_swarm.orchestration.orchestrator import Orchestrator


def _log(tmp_path, name="events.jsonl"):
    return SqliteEventLog(str(tmp_path / name))


def _panel(seed=7, T=60, A=4):
    rng = np.random.default_rng(seed)
    fields = {
        k: rng.normal(0, 0.01, (T, A))
        for k in ("returns", "close", "volume", "turnover",
                  "pe_ratio", "market_cap")
    }
    from quant_swarm.core.backtest import PanelData
    return PanelData(
        fields=fields, dates=[str(i) for i in range(T)],
        assets=[f"a{i}" for i in range(A)], contract_hash="v58-test",
    )


# ----------------------------------------------------------------------
# P0-1：Session 跨轮延续
# ----------------------------------------------------------------------
def test_attach_session_reuses_same_id_and_memory(tmp_path):
    log = _log(tmp_path)
    manager = SessionManager(log)

    first = manager.attach_session("study-alpha", "u1", "round 1")
    manager.append_session_memory(
        first.session_id, {"round": 1, "summary": "上一轮发现动量失效"})

    second = manager.attach_session("study-alpha", "u1", "round 2")
    assert second.session_id == first.session_id
    assert second.state.value == "active"

    ctx = manager.get_memory_for_agent("study-alpha", "analyst_technical")
    assert ctx.session_memory[-1]["round"] == 1

    created = [e for e in log.events
               if e.event_type == "session_created"
               and e.payload.get("explicit_id")]
    resumed = [e for e in log.events if e.event_type == "session_resumed"]
    assert len(created) == 1      # 第二轮不新建
    assert len(resumed) == 1      # 复用有审计事件


def test_attach_session_wrong_user_rejected_and_recorded(tmp_path):
    """负向对照：跨用户复用 session_id 必须确定性拒绝并留痕。"""
    log = _log(tmp_path)
    manager = SessionManager(log)
    manager.attach_session("study-alpha", "u1", "round 1")

    with pytest.raises(ValueError, match="拒绝被 u2 复用"):
        manager.attach_session("study-alpha", "u2", "round 2")

    mismatch = [e for e in log.events if e.event_type == "session_id_mismatch"]
    assert len(mismatch) == 1
    assert mismatch[0].payload["owner_user_id"] == "u1"
    assert not [e for e in log.events if e.event_type == "session_resumed"]


# ----------------------------------------------------------------------
# P0-2：Session 记忆读回进入 prompt
# ----------------------------------------------------------------------
class _Gov:
    """最小治理替身：只承担 token 计费调用，避免绑定轮次配额夹具。"""
    def consume_token(self, n):  # noqa: D401
        pass


class _ProbeAgent(BaseAgent):
    role = "analyst_technical"

    def run(self, *args, **kwargs):  # pragma: no cover - 仅用于 prompt 断言
        raise NotImplementedError


def test_session_memory_enters_prompt_and_hash(tmp_path):
    log = _log(tmp_path)
    llm = create_llm_client(
        event_log=log,
        stub_backend=StubLLMClient("stub", seed=1),
        snapshot_store=None,
    )
    gov = _Gov()

    plain = _ProbeAgent(llm, gov)
    informed = _ProbeAgent(
        llm, gov,
        session_memory_provider=lambda role: "跨轮结论：momentum 家族已失效",
    )

    plain_rec = plain._call_llm("请分析该因子")
    informed_rec = informed._call_llm("请分析该因子")

    assert "跨轮结论" not in plain_rec.prompt
    assert "跨轮结论：momentum 家族已失效" in informed_rec.prompt
    assert plain_rec.content_hash() != informed_rec.content_hash()


def test_session_memory_provider_respects_context_assembler(tmp_path):
    """Assembler 组装的会话记忆带标题，且超预算压缩写显式事件。"""
    log = _log(tmp_path)
    assembler = ContextAssembler(log, max_tokens=20)
    assembled = assembler.assemble(
        [ContextBlock(name="session_memory", content="历史结论" * 20,
                      priority=3)],
        role="codegen", mode="decision", session_id="s1",
    )
    assert assembled.dropped or assembled.tokens <= 20
    assert any(e.event_type == "context_compacted" for e in log.events)


# ----------------------------------------------------------------------
# P0-3：编排层跨轮接线（写读闭环）
# ----------------------------------------------------------------------
def test_orchestrator_uses_one_session_across_rounds(tmp_path):
    log = _log(tmp_path)
    panel = _panel()
    llm = create_llm_client(
        event_log=log,
        stub_backend=StubLLMClient("stub", seed=1),
        snapshot_store=None,
    )
    manager = SessionManager(log)
    orch = Orchestrator(event_log=log, llm=llm, panel=panel,
                        session_manager=manager)

    orch.run(1, total_budget=2, session_id="study-beta",
             user_id="u1", batch_id="beta-round-1")
    orch.run(2, total_budget=2, session_id="study-beta",
             user_id="u1", batch_id="beta-round-2")

    assert set(manager._sessions) == {"study-beta"}
    explicit_created = [e for e in log.events
                        if e.event_type == "session_created"
                        and e.payload.get("explicit_id")]
    assert len(explicit_created) == 1
    resumed = [e for e in log.events if e.event_type == "session_resumed"]
    assert len(resumed) == 1

    # 读回路径：第二轮 Session 记忆确实被 provider 注入 agent prompt。
    injected = [e for e in log.events
                if e.event_type == "session_memory_injected"]
    assert injected, "Session 记忆从未回流进 prompt"
    assert all(e.payload.get("session_id") == "study-beta" for e in injected)


# ----------------------------------------------------------------------
# P1：检查点 + 增量投影
# ----------------------------------------------------------------------
def test_checkpoint_incremental_matches_full_rebuild(tmp_path):
    log = _log(tmp_path)
    manager = SessionManager(log)
    session = manager.create_session("u1", "research")
    manager.append_session_memory(session.session_id, {"round": 0})

    base_seq = log.size()
    cp = log.create_checkpoint("v1", {"session": manager})
    assert cp.last_seq == base_seq   # 快照绑定写入检查点事件之前的位点

    for i in range(1, 4):
        manager.append_session_memory(session.session_id, {"round": i})

    oracle = SessionManager(log)      # 全量重建作为真相
    restored = SessionManager(log)
    events_before_restore = log.size()
    log.restore_checkpoint("v1", {"session": restored})

    assert restored.snapshot_state() == oracle.snapshot_state()
    restored_events = [e for e in log.events
                       if e.event_type == "checkpoint_restored"]
    # 增量回放条数 = 快照位点之后的全部事件（含 checkpoint_created 事件）
    assert restored_events[-1].payload["replayed_events"] == (
        events_before_restore - base_seq)


def test_checkpoint_hash_mismatch_rejected(tmp_path):
    """负向对照：链哈希被改写的检查点必须拒绝恢复并留痕。"""
    log = _log(tmp_path)
    manager = SessionManager(log)
    manager.create_session("u1", "research")
    cp = log.create_checkpoint("tampered", {"session": manager})
    cp.last_hash = "0" * 64
    log.checkpoint_store.save("tampered", cp)

    with pytest.raises(CheckpointError, match="链哈希不匹配"):
        log.restore_checkpoint("tampered", {"session": manager})
    rejected = [e for e in log.events if e.event_type == "checkpoint_rejected"]
    assert rejected and "链哈希" in rejected[-1].payload["error"]


def test_checkpoint_seq_ahead_rejected(tmp_path):
    """负向对照：位点超出当前事件流必须拒绝。"""
    log = _log(tmp_path)
    manager = SessionManager(log)
    manager.create_session("u1", "research")
    cp = log.create_checkpoint("ahead", {"session": manager})
    cp.last_seq = log.size() + 10
    log.checkpoint_store.save("ahead", cp)

    with pytest.raises(CheckpointError, match="位点"):
        log.restore_checkpoint("ahead", {"session": manager})


def test_export_restore_state_roundtrip(tmp_path):
    log = _log(tmp_path)
    manager = SessionManager(log)
    s = manager.create_session("u1", "research")
    manager.append_working_memory(s.session_id, "codegen", {"x": 1})
    manager.append_long_term_memory(s.session_id, {"learning": "L1"})

    state = manager.export_state()
    fresh = SessionManager(log)
    fresh.restore_state(state)
    fresh.set_replay_position(manager.last_seq)

    assert fresh.snapshot_state() == manager.snapshot_state()
    assert fresh.get_memory_for_agent(
        s.session_id, "codegen").long_term_memory == [{"learning": "L1"}]


# ----------------------------------------------------------------------
# P2：命名正名（防止旧口径回流）
# ----------------------------------------------------------------------
def test_goal_terminology_aligned():
    assert "蜂群" not in (Orchestrator.__doc__ or "")
    readme = None
    path = Path(__file__).resolve()
    for parent in path.parents:
        candidate = parent / "README.md"
        if candidate.exists():
            readme = candidate.read_text(encoding="utf-8")
            break
    assert readme is not None
    assert "蜂群式 Agent 协同" not in readme
    assert "受治理多智能体协同" in readme
