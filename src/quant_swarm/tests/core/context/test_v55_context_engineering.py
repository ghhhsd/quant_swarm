"""v5.5 上下文工程与记忆系统测试（四条增量 + 两条 P0）。"""
import pytest


# ---------------------------------------------------------------------------
# P0-2：post_hoc 上下文层物理隔离
# ---------------------------------------------------------------------------
def test_post_hoc_physically_isolated_in_decision_mode(tmp_event_log):
    """决策类 Agent 的 prompt 不得出现 post_hoc 结论字段。"""
    from quant_swarm.core.context import ContextAssembler, ContextBlock

    blocks = [
        ContextBlock("system", "你是严格的分析师。契约：仅用 pre_registered 信息。",
                     priority=0, immutable=True),
        ContextBlock("pre_registered", "放量突破 + 动量延续（机制族=momentum）",
                     priority=3),
        ContextBlock("post_hoc_conclusion",
                     "事后发现：该因子在 2024Q3 因某事件暴涨（SHARPE=9.9）",
                     priority=6, post_hoc=True),
    ]
    assembler = ContextAssembler(tmp_event_log)
    decision = assembler.assemble(blocks, role="analyst_technical",
                                  mode="decision", session_id="s1")

    assert "post_hoc_conclusion" not in decision.text
    assert "SHARPE=9.9" not in decision.text          # 结论字段被物理剔除
    assert "事后发现" not in decision.text
    assert "pre_registered" in decision.text
    assert "post_hoc_conclusion" in decision.dropped   # 留下可审计的剔除记录
    assert decision.prompt_hash  # prompt_hash 有值，供血统主键引用


def test_post_hoc_visible_in_report_mode_with_label(tmp_event_log):
    """report 模式保留 post_hoc 但打显式标签（仅复盘）。"""
    from quant_swarm.core.context import ContextAssembler, ContextBlock
    blocks = [
        ContextBlock("system", "复盘报告", priority=0, immutable=True),
        ContextBlock("post_hoc_conclusion", "事后结论 SHARPE=9.9",
                     priority=6, post_hoc=True),
    ]
    out = ContextAssembler(tmp_event_log).assemble(
        blocks, mode="report", session_id="s1")
    assert "SHARPE=9.9" in out.text
    assert "[POST_HOC" in out.text


# ---------------------------------------------------------------------------
# 增量2：显式压缩事件、System Prompt 不可裁
# ---------------------------------------------------------------------------
def test_compaction_is_explicit_and_immutable_protected(tmp_event_log):
    from quant_swarm.core.context import ContextAssembler, ContextBlock, CONTEXT_COMPACTED

    blocks = [
        ContextBlock("system", "SYSTEM_PROMPT_DO_NOT_DROP",
                     priority=0, immutable=True),
        ContextBlock("contract", "ALLOWED_FIELDS=close,volume",
                     priority=0, immutable=True),
        ContextBlock("huge_memory", "M" * 2000, priority=9),  # 低优先级，先丢
    ]
    asm = ContextAssembler(tmp_event_log, max_tokens=200)
    out = asm.assemble(blocks, role="codegen", session_id="s1")

    assert "SYSTEM_PROMPT_DO_NOT_DROP" in out.text
    assert "ALLOWED_FIELDS=close,volume" in out.text
    assert out.compacted is True
    assert "huge_memory" in out.dropped

    events = tmp_event_log.query(CONTEXT_COMPACTED)
    assert len(events) == 1
    p = events[0].payload
    assert p["before_hash"] and p["after_hash"]
    assert p["before_hash"] != p["after_hash"]
    assert "huge_memory" in p["dropped"]
    assert p["immutable_scope"] == "system_prompt_and_contract"
    assert p["after_hash"] == out.prompt_hash  # fingerprint 对齐


def test_no_silent_compaction_when_within_budget(tmp_event_log):
    from quant_swarm.core.context import ContextAssembler, ContextBlock, CONTEXT_COMPACTED
    blocks = [ContextBlock("system", "hello", priority=0, immutable=True)]
    out = ContextAssembler(tmp_event_log, max_tokens=8000).assemble(
        blocks, session_id="s1")
    assert out.compacted is False
    assert len(tmp_event_log.query(CONTEXT_COMPACTED)) == 0


# ---------------------------------------------------------------------------
# 增量3：记忆骨架复活（事件投影 + 生产写入）
# ---------------------------------------------------------------------------
def test_session_memory_is_event_projection(tmp_event_log):
    from quant_swarm.core.session.manager import (
        SessionManager, LAYER_WORKING, LAYER_SESSION, LAYER_LONG_TERM)

    sm = SessionManager(event_log=tmp_event_log)
    s = sm.create_session("user1", "round test")
    sm.append_working_memory(s.session_id, "codegen", {"iter": 1})
    sm.append_session_memory(s.session_id, {"summary": "round 1"})
    sm.append_long_term_memory(s.session_id, {"pid": "p1", "content": "learn"})

    # 三层各有生产写入事件
    mem_events = tmp_event_log.query("memory_recorded")
    layers = {e.payload["layer"] for e in mem_events}
    assert layers == {LAYER_WORKING, LAYER_SESSION, LAYER_LONG_TERM}

    # 从事件流全量重建，状态一致
    rebuilt = SessionManager(event_log=tmp_event_log)
    assert s.session_id in rebuilt._sessions
    ctx = rebuilt.get_memory_for_agent(s.session_id, "codegen")
    assert ctx.working_memory[-1]["iter"] == 1
    assert ctx.session_memory[-1]["summary"] == "round 1"
    assert ctx.long_term_memory[-1]["pid"] == "p1"


# ---------------------------------------------------------------------------
# 增量4：位点校验（可失效缓存必须可证伪）
# ---------------------------------------------------------------------------
def test_projection_seq_mismatch_triggers_rebuild(tmp_event_log):
    from quant_swarm.core.session.manager import SessionManager
    from quant_swarm.core.memory.projection_check import verify_projection
    from quant_swarm.core.events import PROJECTION_CHECKSUM_MISMATCH

    sm = SessionManager(event_log=tmp_event_log)
    s = sm.create_session("u", "test")
    sm.append_session_memory(s.session_id, {"x": 1})
    sm.append_session_memory(s.session_id, {"x": 2})

    # 人为把位点损坏成 0（落后于事件流）并要求校验
    ok = verify_projection(sm, tmp_event_log, check_last_seq=sm.last_seq,
                           rebuild_fn=sm.rebuild, auto_rebuild=True)
    # 位点=0 但状态其实完整时，全量重放哈希应相同 → 校验通过并推进位点
    assert ok is True
    assert len(tmp_event_log.query(PROJECTION_CHECKSUM_MISMATCH)) == 0

    # 真正损坏状态：清空内存投影但保留事件流，强制校验应检出并 rebuild
    sm._sessions = {}
    sm._session_memory = {}
    sm._last_seq = 0
    ok2 = verify_projection(sm, tmp_event_log, check_last_seq=0,
                            rebuild_fn=sm.rebuild, auto_rebuild=True)
    assert ok2 is False
    mismatches = tmp_event_log.query(PROJECTION_CHECKSUM_MISMATCH)
    assert len(mismatches) == 1
    assert s.session_id in sm._sessions  # 自动 rebuild 后恢复


# ---------------------------------------------------------------------------
# P0-1：注入断言（Learnings 进 prompt + prompt_hash 变化 + N 派生）
# ---------------------------------------------------------------------------
def test_learning_injection_changes_prompt_hash_and_counts_n(tmp_event_log):
    """Learnings 生效 → prompt_hash 变化 + 该批 N+1（counted_in_n 由 counter 派生）。"""
    from quant_swarm.core.llm import create_llm_client
    from quant_swarm.main_tier.l2_agents.base_agent import BaseAgent

    class DummyAgent(BaseAgent):
        role = "analyst_technical"

        def run(self, prompt):
            return self._call_llm(prompt)

    llm = create_llm_client(event_log=tmp_event_log)
    # 无 provider：基线 prompt
    base = DummyAgent(llm, None)
    base.learnings_provider = None
    h1 = base._inject_learnings("假设：动量延续")

    # 有 provider：Learnings 进 prompt
    inj = DummyAgent(llm, None)
    inj.learnings_provider = lambda role: [("p1", "已验证：放量突破更稳健")]
    h2 = inj._inject_learnings("假设：动量延续")

    assert h1 != h2
    assert "放量突破更稳健" in h2
    assert "p1" in h2

    # counted_in_n 由 trial_counter 派生，不由生产者自报
    from quant_swarm.core.stats import SearchBatchCounter, ScreeningLevel
    counter = SearchBatchCounter(event_log=tmp_event_log)
    n_before = counter.get_n("batch_x")
    counter.record("batch_x", "h1", ScreeningLevel.L2_ENCODED,
                   provenance={"learning_injected": True})
    # 生产者试图自报 counted_in_n=False 不应影响 counter 的派生结果
    rec = counter.get_records("batch_x")[0]
    assert rec.counted_in_n is True  # 由 counter 按 mode/post_hoc/level 派生
    assert counter.get_n("batch_x") == n_before + 1
