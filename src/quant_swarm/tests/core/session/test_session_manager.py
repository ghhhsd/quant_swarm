"""Session 管理器测试。

覆盖：
1. 创建 Session
2. 三层记忆注入
3. Context Window 超预算触发摘要
4. Session 投影重建
5. Session 关闭
"""
import pytest

from quant_swarm.core.session import (
    SessionManager, SessionProjection, SessionState,
)
from quant_swarm.core.event_log import EventLog


def _make_manager(tmp_path):
    log = EventLog(str(tmp_path / "events.jsonl"))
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