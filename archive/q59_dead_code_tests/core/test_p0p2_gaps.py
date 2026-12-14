"""P0/P1/P2 缺口补齐的回归测试。

覆盖第一次架构审查列出但 v5.5 首轮未落地的项：
- P0：投影按时间顺序回放、SkillStore 状态机重建、权重事件化
- P1：事件作用域隔离（哈希链内）
- P2：PromptStore.retract 与内容去重、弃用标记
"""
import json
import sqlite3
import warnings

import pytest

from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.core.memory.factor_memory import FactorMemory, FactorState
from quant_swarm.core.lineage.lineage_graph import LineageGraph
from quant_swarm.main_tier.l6_skillstore.skill_store import SkillStore
from quant_swarm.main_tier.l6_skillstore.state_machine import SkillState
from quant_swarm.main_tier.l6_skillstore.factor_lifecycle import FactorLifecycleManager
from quant_swarm.main_tier.l7_agent_evolution.prompt_store import PromptStore
from quant_swarm.main_tier.l2_agents.llm_client import LLMCallRecord


class _FakeLLM:
    name = "fake"
    model = "fake"

    def complete(self, *a, **kw):
        class R:
            content = "x"
        return R()


def _calls():
    return [LLMCallRecord(
        agent_role="analyst", model="stub", temperature=0.5,
        prompt="p", output="x", tokens_in=10, tokens_out=20, seed=42,
    )]


# ---------------------------------------------------------------- P0-1
def test_factor_memory_rebuilds_in_append_order_not_event_type(tmp_path):
    """promote 后再 retired，最终必须是 RETIRED（旧实现按类型顺序会错）。"""
    log = SqliteEventLog(str(tmp_path / "e.jsonl"))
    log.append("promoted", {"fid": "f1", "expression": "x"})
    log.append("factor_state_transition", {
        "fid": "f1", "from_state": "active", "to_state": "retired",
    })

    mem = FactorMemory(event_log=log)
    assert mem.get("f1").state == FactorState.RETIRED


def test_lineage_graph_rebuilds_in_append_order(tmp_path):
    """血统图状态覆盖同样按 append 顺序，最后一条为 retired。"""
    log = SqliteEventLog(str(tmp_path / "e.jsonl"))
    log.append("promoted", {"fid": "f1"})
    log.append("factor_state_transition", {
        "fid": "f1", "from_state": "active", "to_state": "retired",
    })
    g = LineageGraph(event_log=log)
    assert g._graph.nodes["factor:f1"]["state"] == "retired"


# ---------------------------------------------------------------- P0-2
def test_skill_store_state_machine_rebuild_after_restart(tmp_path):
    """重启后状态机必须是 COMMITTED，不能退回 DRAFT 重写倒退事件。"""
    log = SqliteEventLog(str(tmp_path / "e.jsonl"))
    store = SkillStore(event_log=log)
    store.draft("f1", "code", {}, _calls())
    store.accept("f1", "ok")
    store.commit("f1", "done")

    restarted = SkillStore(event_log=log)
    assert restarted.state_machine.get_state("f1") == SkillState.COMMITTED
    assert restarted.get("f1").state == SkillState.COMMITTED
    # 重启后提交应幂等，不写倒退事件
    with pytest.raises(ValueError):
        restarted.accept("f1", "ok-again")


# ---------------------------------------------------------------- P0-3
def test_weight_change_is_eventized_and_projected(tmp_path):
    """retire 归零与容量降权都写事件，FactorMemory 投影可见。"""
    log = SqliteEventLog(str(tmp_path / "e.jsonl"))
    lc = FactorLifecycleManager(event_log=log)
    lc.register("f1")
    lc.promote("f1")
    lc.retire("f1", "decayed")

    transitions = log.query("factor_state_transition", filter={"fid": "f1"})
    assert transitions[-1].payload["weight_multiplier"] == 0.0
    mem = FactorMemory(event_log=log)
    assert mem.get("f1").state == FactorState.RETIRED
    assert mem.get("f1").weight_multiplier == 0.0


def test_weight_only_change_writes_dedicated_event(tmp_path):
    """状态不变仅降权（容量衰减）也要落事件。"""
    log = SqliteEventLog(str(tmp_path / "e.jsonl"))
    lc = FactorLifecycleManager(event_log=log)
    lc.register("f1")
    lc.promote("f1")
    lc.update_state("f1", oos_sharpe=0.9, oos_ic=0.09,
                    capacity_status="watch")

    weights = log.query("factor_weight_updated", filter={"fid": "f1"})
    assert weights and weights[-1].payload["weight_multiplier"] == 0.7
    mem = FactorMemory(event_log=log)
    assert mem.get("f1").weight_multiplier == 0.7


# ---------------------------------------------------------------- P1
def test_event_scope_is_hashed_and_filtered(tmp_path):
    """作用域写入 payload 保留键，进哈希链、可按作用域隔离查询。"""
    log = SqliteEventLog(str(tmp_path / "e.jsonl"))
    log.append("memory_recorded", {"layer": "session"},
               scope={"session_id": "s1", "user_id": "u1"})
    log.append("memory_recorded", {"layer": "session"},
               scope={"session_id": "s2", "user_id": "u1"})

    assert len(log.query("memory_recorded", scope={"session_id": "s1"})) == 1
    assert len(log.query("memory_recorded", scope={"user_id": "u1"})) == 2
    # 作用域进哈希链：篡改落库的 _scope 会被 verify_chain 抓到
    ev = log.query("memory_recorded", scope={"session_id": "s1"})[0]
    assert ev.scope == {"session_id": "s1", "user_id": "u1"}
    assert not log.verify_chain()

    # 越权直写：触发器是 INSERT-only 的第一道防线，哈希链是兜底
    conn = sqlite3.connect(str(tmp_path / "e.jsonl"))
    conn.execute("DROP TRIGGER events_no_update")
    row_id, payload_json = conn.execute(
        "SELECT id, payload FROM events WHERE event_type='memory_recorded' "
        "ORDER BY id LIMIT 1").fetchone()
    payload = json.loads(payload_json)
    payload["_scope"]["session_id"] = "hacked"
    conn.execute(
        "UPDATE events SET payload=? WHERE id=?",
        (json.dumps(payload, ensure_ascii=False, sort_keys=True), row_id))
    conn.commit()
    conn.close()

    assert log.verify_chain()  # 链被破坏 → 检出


# ---------------------------------------------------------------- P2
def test_prompt_store_retract_and_dedup(tmp_path):
    log = SqliteEventLog(str(tmp_path / "e.jsonl"))
    store = PromptStore(event_log=log)
    role = next(iter(store._learnings))
    h = store.append(role, "learn-a")
    assert h and store.append(role, "learn-a") is None  # 去重
    assert "learn-a" in store.get(role)

    assert store.retract(role, h) is True
    assert "learn-a" not in store.get(role)
    assert store.retract(role, h) is False  # 未命中不写事件
    assert log.query("prompt_retracted", filter={"content_hash": h})


def test_legacy_components_emit_deprecation(tmp_path):
    """遗留组件保留导入但显式标记弃用。"""
    from quant_swarm.main_tier.l7_agent_evolution.shared_memory import SharedMemory
    with warnings.catch_warnings(record=True) as ws:
        warnings.simplefilter("always")
        SharedMemory()
        assert any(w.category is DeprecationWarning for w in ws)
