"""事件 Effect 唯一索引（Q82 / 设计稿 §3.5，append 层硬失败）。

覆盖：
- primary Effect 同键二次 append → DuplicateEffectError（Q77 硬失败、事务回滚）
- replay 审计事件（replayed=True）复用同键 → 允许（否则命中读回自锁）
- 无 _effect 事件 → 不受索引影响（零行为变更）
- LLM_CALL_REDO 的顶层 effect_key 字段 → 不误抓（只认 _effect 保留键）
- 命中读回路径（EFFECT_REPLAYED）→ 不触发重复
- DB 索引兜底：绕过 append 直接 SQL INSERT 同键 → IntegrityError
- 索引只对 primary 生效（partial index 真实存在）
- 不同逻辑键 / 不同 run → 各自写入不冲突
"""
import json
import sqlite3

import pytest

from quant_swarm.core import events as flow_events
from quant_swarm.core.effect import (
    RESUME, ExecutionState, TrialReplayContext,
    DuplicateEffectError, build_effect_payload, attach_effect,
    compute_effect_key, compute_trial_effect_key,
)
from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.core.event_log.event import Event
from quant_swarm.core.invariant.hash import canonical_json
from quant_swarm.core.stats import ScreeningLevel


def _primary(log, key, fp="fp-1", *, run_id="r1", event_type=None):
    """写一个 primary Effect 事件（走 append）。"""
    meta = build_effect_payload(key, "LLM", "llm.complete", fp)
    payload = attach_effect({"n": 1}, meta)
    return log.append(event_type or flow_events.LLM_CALL_COMPLETED,
                      payload, scope={"run_id": run_id})


def _replay(log, key, fp="fp-1", *, run_id="r1"):
    """写一个 replay 审计事件（replayed=True，走 append）。"""
    meta = build_effect_payload(key, "LLM", "llm.complete", fp, replayed=True)
    payload = attach_effect({"n": 1}, meta)
    return log.append(flow_events.EFFECT_REPLAYED,
                      payload, scope={"run_id": run_id})


def _key(op="llm.complete", run_id="r1", **params):
    return compute_effect_key(
        "LLM", op, {"run_id": run_id}, params or {"p": 1},
        "impl-v1", "openai/gpt@2026-01",
    )


# ---- 1. primary 重复硬失败 + 事务回滚 ---------------------------------

def test_primary_duplicate_hard_fails_and_rolls_back(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.db"))
    _primary(log, "k1")
    before = log.size()
    with pytest.raises(DuplicateEffectError):
        _primary(log, "k1")
    assert log.size() == before          # 被拒事件未落库
    assert log.verify_chain() == []       # 链未被破坏


# ---- 2. replay 审计事件复用同键允许 ------------------------------------

def test_replay_event_reuses_key_without_conflict(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.db"))
    _primary(log, "k1")
    _replay(log, "k1")                    # 不抛
    _replay(log, "k1")                    # 多次 replay 也允许
    assert log.size() == 3
    state = ExecutionState.from_events(list(log.events), "r1")
    assert state.effects["k1"].replay_count == 2


# ---- 3. 无 _effect 事件不受索引影响 ------------------------------------

def test_events_without_effect_unaffected(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.db"))
    for i in range(5):
        log.append("plain_event", {"i": i})   # 无 scope、无 _effect
    assert log.size() == 5


# ---- 4. LLM_CALL_REDO 顶层 effect_key 不误抓 ---------------------------

def test_redo_top_level_effect_key_not_indexed(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.db"))
    _primary(log, "k1")
    # REDO 是审计留痕，effect_key 在 payload 顶层而非 _effect 保留键
    for _ in range(2):
        log.append(flow_events.LLM_CALL_REDO,
                   {"effect_key": "k1", "reason": "redo"},
                   scope={"run_id": "r1"})
    assert log.size() == 3


# ---- 5. 命中读回路径不触发重复（端到端，接 trial_replay） --------------

def test_trial_hit_path_does_not_trip_index(tmp_path):
    """第 3 步 N 读回：命中后写 EFFECT_REPLAYED 复用键，不得被索引拦。"""
    from quant_swarm.core.config import KernelConfig
    from quant_swarm.main_tier.l0_governance import GovernanceLayer
    log = SqliteEventLog(str(tmp_path / "events.db"))
    gov = GovernanceLayer(KernelConfig(), event_log=log)
    ctx = TrialReplayContext(
        run_id="r1", state=ExecutionState(run_id="r1"),
        event_log=log, mode=RESUME,
    )
    gov.replay_context = ctx
    kw = dict(batch_id="b", hid="h", screening_level=ScreeningLevel.BACKTESTED,
              narrative_hash="n", policy_hash="p", mode="production")
    gov.record_trial("b", "h", 0.5, 252,
                     screening_level=ScreeningLevel.BACKTESTED,
                     narrative_hash="n", policy_hash="p",
                     consume_backtest=False)
    ctx.state = ExecutionState.from_events(list(log.events), "r1")
    key = compute_trial_effect_key(ctx, **kw)
    gov.record_trial("b", "h", 0.5, 252,
                     screening_level=ScreeningLevel.BACKTESTED,
                     narrative_hash="n", policy_hash="p",
                     consume_backtest=False)
    # 1 primary + 1 EFFECT_REPLAYED（同键），无异常
    assert log.size() == 2
    assert ctx.state.effects[key].replay_count >= 0


# ---- 6. DB 唯一索引兜底：直接 SQL INSERT 同键被拦 ----------------------

def test_db_index_catches_direct_insert(tmp_path):
    """绕过 append 直接写基表 → DB partial 唯一索引兜底（Q77 最后防线）。"""
    path = str(tmp_path / "events.db")
    log = SqliteEventLog(path)
    _primary(log, "k1")
    conn = sqlite3.connect(path)
    payload = attach_effect({"n": 2},
                            build_effect_payload("k1", "LLM", "llm.complete", "fp-1"))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO events(event_type, payload, timestamp, prev_hash, content_hash) "
            "VALUES (?, ?, ?, ?, ?)",
            (flow_events.LLM_CALL_COMPLETED,
             json.dumps(payload, ensure_ascii=False, sort_keys=True),
             2.0, "x", "y"),
        )
    conn.close()


# ---- 7. 索引真实存在且为 partial（只索引 primary） ---------------------

def test_partial_unique_index_exists(tmp_path):
    path = str(tmp_path / "events.db")
    log = SqliteEventLog(path)
    conn = sqlite3.connect(path)
    rows = conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type='index' "
        "AND name='idx_events_effect_primary'"
    ).fetchall()
    assert len(rows) == 1
    sql = rows[0][1].upper()
    assert "UNIQUE" in sql and "JSON_EXTRACT" in sql
    assert "REPLAYED" in sql             # partial 条件存在
    conn.close()


# ---- 8. 不同逻辑键 / 不同 run 各自独立 --------------------------------

def test_distinct_keys_and_runs_coexist(tmp_path):
    log = SqliteEventLog(str(tmp_path / "events.db"))
    k_r1 = _key("llm.complete", "r1", p=1)
    k_r1_other = _key("llm.complete", "r1", p=2)
    k_r2 = _key("llm.complete", "r2", p=1)   # run_id 进 scope → 不同键
    assert len({k_r1, k_r1_other, k_r2}) == 3
    _primary(log, k_r1, run_id="r1")
    _primary(log, k_r1_other, run_id="r1")
    _primary(log, k_r2, run_id="r2")
    assert log.size() == 3
