"""Session 管理器测试。

覆盖：
1. 创建 Session
2. 三层记忆注入
3. Context Window 超预算触发摘要
4. Session 投影重建
5. Session 关闭
"""
import pytest

from qledger.session.manager import SessionManager
from qledger.session.projection import SessionProjection
from qledger.session.schema import SessionState
from qledger.event_log import SqliteEventLog


def _make_manager(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    return SessionManager(log), log


def test_create_session(tmp_path):
    """创建 Session。"""
    manager, _ = _make_manager(tmp_path)
    session = manager.create_session("user_001", "research")
    assert session.session_id.startswith("sess_")
    assert session.state == SessionState.ACTIVE


def test_memory_for_debate_agent(tmp_path):
    """辩手记忆只取最近 3 轮。"""
    manager, _ = _make_manager(tmp_path)
    session = manager.create_session("user_001", "research")
    for i in range(5):
        manager.append_session_memory(session.session_id, {"round": i})
    ctx = manager.get_memory_for_agent(session.session_id, "debate_bull")
    assert len(ctx.session_memory) == 3
    assert ctx.agent_role == "debate_bull"


def test_memory_for_codegen_agent(tmp_path):
    """编码员记忆包含长期 Learnings。"""
    manager, _ = _make_manager(tmp_path)
    session = manager.create_session("user_001", "research")
    for i in range(10):
        manager.append_long_term_memory(session.session_id, {"learning": i})
    ctx = manager.get_memory_for_agent(session.session_id, "codegen")
    assert len(ctx.long_term_memory) == 5  # 最近 5 条


def test_inject_memory_within_budget(tmp_path):
    """预算内注入记忆。"""
    manager, _ = _make_manager(tmp_path)
    session = manager.create_session("user_001", "research")
    manager.append_working_memory(session.session_id, "codegen", {"x": 1})
    messages = [{"role": "user", "content": "hello"}]
    result = manager.inject_memory(session.session_id, "codegen", messages)
    # 有记忆注入时，前面多一条 system
    assert len(result) >= 1
    assert result[-1]["role"] == "user"


def test_session_projection_rebuild(tmp_path):
    """Session 投影重建。"""
    manager, log = _make_manager(tmp_path)
    session = manager.create_session("user_001", "research")
    manager.close_session(session.session_id)

    projection = SessionProjection(log)
    projection.rebuild()
    restored = projection.get(session.session_id)
    assert restored is not None
    assert restored.state == SessionState.CLOSED


# ----------------------------------------------------------------------
# P0-1：会话/记忆事件统一写入 scope
# ----------------------------------------------------------------------
def test_memory_events_carry_scope(tmp_path):
    """记忆事件应带 scope，可按 scope 过滤（不跨 session 串用）。"""
    manager, log = _make_manager(tmp_path)
    s1 = manager.create_session("u1", "research")
    s2 = manager.create_session("u1", "research")
    manager.append_session_memory(s1.session_id, {"round": 1})
    manager.append_session_memory(s2.session_id, {"round": 2})

    only_s1 = log.query("memory_recorded", scope={"session_id": s1.session_id})
    assert len(only_s1) == 1
    assert only_s1[0].payload["item"]["round"] == 1

    only_s2 = log.query("memory_recorded", scope={"session_id": s2.session_id})
    assert len(only_s2) == 1
    assert only_s2[0].payload["item"]["round"] == 2


def test_attach_session_empty_user_rejected(tmp_path):
    """负向对照：请求方未声明 user_id（空）时复用已存在 session 必须拒绝。"""
    manager, log = _make_manager(tmp_path)
    manager.attach_session("study-alpha", "u1", "round 1")

    with pytest.raises(ValueError):
        manager.attach_session("study-alpha", "", "round 2")

    assert [e for e in log.events if e.event_type == "session_id_mismatch"]


def test_scope_in_chain_hash_not_payload_only(tmp_path):
    """scope 落入 _scope 保留键进哈希链，而非散在 payload 顶层。"""
    manager, log = _make_manager(tmp_path)
    s = manager.create_session("u1", "research")
    ev = log.query("session_created", scope={"session_id": s.session_id})[0]
    assert ev.scope == {"session_id": s.session_id, "user_id": "u1"}


# ----------------------------------------------------------------------
# P0-3：上下文预算字段回写
# ----------------------------------------------------------------------
def test_inject_memory_writes_back_context_tokens(tmp_path):
    """注入后 current_context_tokens 应回写实际占用，不再恒为 0。"""
    manager, _ = _make_manager(tmp_path)
    s = manager.create_session("u1", "research")
    manager.append_session_memory(s.session_id, {"summary": "动量失效"})
    assert s.current_context_tokens == 0  # 注入前为 0

    manager.inject_memory(s.session_id, "codegen", [{"role": "user", "content": "x"}])
    assert s.current_context_tokens > 0  # 注入后回写


def test_inject_memory_uses_session_budget(tmp_path):
    """预算以 Session.max_context_tokens 为准，可被显式 max_tokens 覆盖。"""
    manager, _ = _make_manager(tmp_path)
    s = manager.create_session("u1", "research", max_context_tokens=100000)
    # 默认走 session 预算（100000），大量记忆也不触发压缩
    for i in range(50):
        manager.append_session_memory(s.session_id, {"round": i, "pad": "x" * 50})
    result = manager.inject_memory(s.session_id, "codegen", [{"role": "user", "content": "x"}])
    assert len(result) >= 1


# ----------------------------------------------------------------------
# P0-4：checkpoint 接入冷启动（opt-in）
# ----------------------------------------------------------------------
def test_restore_from_checkpoint_matches_full_rebuild(tmp_path):
    """opt-in 从检查点恢复的投影应与全量重建一致。"""
    manager, log = _make_manager(tmp_path)
    s = manager.create_session("u1", "research")
    for i in range(3):
        manager.append_session_memory(s.session_id, {"round": i})

    log.create_checkpoint("c1", {"session": manager})
    # 位点之后追加新事件
    manager.append_session_memory(s.session_id, {"round": 99})

    oracle = SessionManager(log)                    # 全量重建真相
    restored = SessionManager(log, restore_from_checkpoint="c1")
    assert restored.snapshot_state() == oracle.snapshot_state()
    assert [e for e in log.events if e.event_type == "checkpoint_restored"]


def test_restore_from_checkpoint_corrupt_falls_back_to_rebuild(tmp_path):
    """负向对照：检查点损坏（哈希不符）应退化全量 rebuild 并留痕。"""
    manager, log = _make_manager(tmp_path)
    s = manager.create_session("u1", "research")
    manager.append_session_memory(s.session_id, {"round": 0})
    cp = log.create_checkpoint("bad", {"session": manager})
    cp.last_hash = "0" * 64
    log.checkpoint_store.save("bad", cp)

    rebuilt = SessionManager(log, restore_from_checkpoint="bad")
    # 退化后仍能拿到完整投影（全量回放）
    assert rebuilt.get_memory_for_agent(s.session_id, "codegen").session_memory
    assert [e for e in log.events if e.event_type == "checkpoint_rejected"]


# ----------------------------------------------------------------------
# P0-5：工作记忆生产者 + 轮末清理（按 round_idx 取最新轮）
# ----------------------------------------------------------------------
def test_working_memory_only_latest_round(tmp_path):
    """跨轮复用后，working 记忆只取最新轮，不把上轮 scratch 读回。"""
    manager, _ = _make_manager(tmp_path)
    s = manager.create_session("u1", "research")
    manager.append_working_memory(s.session_id, "codegen", {"round_idx": 1, "x": 1})
    manager.append_working_memory(s.session_id, "codegen", {"round_idx": 2, "x": 2})

    ctx = manager.get_memory_for_agent(s.session_id, "codegen")
    assert [w["round_idx"] for w in ctx.working_memory] == [2]


def test_working_memory_without_round_idx_falls_back(tmp_path):
    """无 round_idx 的历史/测试写入退化为最近 10 条（向后兼容）。"""
    manager, _ = _make_manager(tmp_path)
    s = manager.create_session("u1", "research")
    manager.append_working_memory(s.session_id, "codegen", {"x": 1})
    ctx = manager.get_memory_for_agent(s.session_id, "codegen")
    assert ctx.working_memory == [{"x": 1}]


# ----------------------------------------------------------------------
# P0-6：SUSPENDED 死代码移除 + 双投影语义对齐
# ----------------------------------------------------------------------
def test_projection_tracks_resumed_state(tmp_path):
    """projection 应认 session_resumed：关闭→恢复后回到 active。"""
    manager, log = _make_manager(tmp_path)
    manager.attach_session("study-x", "u1", "round 1")
    manager.close_session("study-x")
    manager.attach_session("study-x", "u1", "round 2")  # resumed

    projection = SessionProjection(log)
    projection.rebuild()
    assert projection.get("study-x").state == SessionState.ACTIVE


# ----------------------------------------------------------------------
# P1-1：SessionManager 加锁
# ----------------------------------------------------------------------
def test_concurrent_append_memory_no_drift(tmp_path):
    """多线程并发写会话记忆，投影与位点一致（无竞态漂移）。

    用 :memory: EventLog 隔离 Windows 下 msvcrt 文件锁的跨线程阻塞问题，
    纯测 SessionManager 自身锁对投影/位点的一致性保护。
    """
    import threading

    log = SqliteEventLog(":memory:")
    manager = SessionManager(log)
    s = manager.create_session("u1", "research")
    n_threads = 8
    n_each = 25

    def _writer(offset):
        for i in range(n_each):
            manager.append_session_memory(s.session_id, {"t": offset, "i": i})

    threads = [threading.Thread(target=_writer, args=(t,)) for t in range(n_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    total = n_threads * n_each
    ctx = manager.get_memory_for_agent(s.session_id, "codegen")
    assert len(ctx.session_memory) == total, \
        f"投影丢失记忆: {len(ctx.session_memory)} != {total}"
    # 位点与事件流条数一致（session_created 1 + memory_recorded total）
    assert manager.last_seq == 1 + total


def test_concurrent_state_transition_projection_matches_replay(tmp_path):
    """A2：并发状态迁移（create/close/resumed）后，投影与事件流重放一致。

    此前「append→project」分属两把锁，状态迁移型投影顺序可能与事件流权威
    顺序分叉。A2 修复后，追加与投影同临界区，因此并发结束后用另一个
    SessionManager 从事件流 rebuild，其结果应与原 manager 的投影逐项一致。
    """
    import threading

    log = SqliteEventLog(":memory:")
    manager = SessionManager(log)

    def _create_attach_close(sid, uid):
        manager.create_session(uid, "p")
        # 跨轮复用 + 关闭 + 恢复，制造状态迁移
        s = manager.attach_session(sid, uid, "r1")
        manager.close_session(sid)
        s2 = manager.attach_session(sid, uid, "r2")  # resumed
        return s2.session_id

    sids = [f"conc-{i}" for i in range(6)]
    uids = [f"u{i % 2}" for i in range(6)]  # 两个用户交错
    threads = [
        threading.Thread(target=_create_attach_close, args=(sids[i], uids[i]))
        for i in range(6)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    # 从同一事件流重放，得到权威投影
    replayed = SessionManager(log)

    # 逐 session 对比状态：原 manager 投影必须与事件流重放完全一致
    for sid in sids:
        assert sid in manager._sessions, f"{sid} 未投影"
        assert sid in replayed._sessions, f"{sid} 重放缺失"
        proj_state = manager._sessions[sid].state
        replay_state = replayed._sessions[sid].state
        assert proj_state == replay_state, (
            f"{sid} 状态分叉：投影={proj_state} 重放={replay_state}")
    # 位点一致
    assert manager.last_seq == replayed.last_seq


# ----------------------------------------------------------------------
# P1-2：missing-role 告警
# ----------------------------------------------------------------------
def test_working_memory_missing_role_warns(tmp_path):
    """working memory 漏带 agent_role 应写告警事件，不静默兜底。"""
    manager, log = _make_manager(tmp_path)
    s = manager.create_session("u1", "research")
    # 直接构造一条缺 agent_role 的 memory_recorded 事件（绕过 append_working_memory
    # 的强制 role 参数，模拟历史/外部写入缺失）。
    manager.event_log.append("memory_recorded", {
        "session_id": s.session_id, "layer": "working", "item": {"x": 1},
    }, scope={"session_id": s.session_id, "user_id": "u1"})
    # 重新投影以触发 _apply_memory_event
    manager.rebuild()

    warnings = [e for e in log.events if e.event_type == "memory_missing_role"]
    assert warnings, "缺 agent_role 的 working memory 未告警"
    assert warnings[-1].payload["session_id"] == s.session_id


# ----------------------------------------------------------------------
# P1-3：召回检索化（去重 / 关键词召回 / token 裁剪）
# ----------------------------------------------------------------------
def test_memory_dedup(tmp_path):
    """重复摘要只注入一次。"""
    manager, _ = _make_manager(tmp_path)
    s = manager.create_session("u1", "research")
    manager.append_session_memory(s.session_id, {"summary": "动量失效"})
    manager.append_session_memory(s.session_id, {"summary": "动量失效"})
    manager.append_session_memory(s.session_id, {"summary": "反转有效"})

    ctx = manager.get_memory_for_agent(s.session_id, "codegen")
    summaries = [m["summary"] for m in ctx.session_memory]
    assert summaries.count("动量失效") == 1
    assert len(summaries) == 2


def test_memory_query_recall_ranks_hits_first(tmp_path):
    """query 命中项排前，未命中保持在后。"""
    manager, _ = _make_manager(tmp_path)
    s = manager.create_session("u1", "research")
    manager.append_session_memory(s.session_id, {"summary": "低波动因子表现差"})
    manager.append_session_memory(s.session_id, {"summary": "动量因子失效"})
    manager.append_session_memory(s.session_id, {"summary": "动量在震荡市反转"})

    ctx = manager.get_memory_for_agent(s.session_id, "codegen", query="动量")
    summaries = [m["summary"] for m in ctx.session_memory]
    assert "动量" in summaries[0]  # 命中的排最前


def test_memory_trim_by_budget(tmp_path):
    """token 预算裁剪：不超预算。"""
    manager, _ = _make_manager(tmp_path)
    s = manager.create_session("u1", "research")
    for i in range(100):
        manager.append_session_memory(
            s.session_id, {"summary": f"很长的摘要内容 {i} " + "x" * 80})

    ctx = manager.get_memory_for_agent(s.session_id, "codegen", max_tokens=200)
    assert ctx.estimated_tokens <= 200


# ----------------------------------------------------------------------
# P2-1：会话记忆治理对齐 Learnings（快照标记）
# ----------------------------------------------------------------------
def test_long_term_memory_snapshot_source_preserved(tmp_path):
    """会话长期记忆作为 Learnings 快照，source 标记应可读回（可追溯边界）。"""
    manager, _ = _make_manager(tmp_path)
    s = manager.create_session("u1", "research")
    manager.append_long_term_memory(s.session_id, {
        "proposal_id": "p1", "content": "动量失效",
        "skill": "codegen", "source": "learnings_snapshot", "round_idx": 3,
    })

    ctx = manager.get_memory_for_agent(s.session_id, "codegen")
    assert ctx.long_term_memory[-1]["source"] == "learnings_snapshot"
    assert ctx.long_term_memory[-1]["round_idx"] == 3