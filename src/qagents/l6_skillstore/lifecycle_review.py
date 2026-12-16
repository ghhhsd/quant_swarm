"""L6 因子池治理入口（Q110 方案 C：先接线、只用 oos_sharpe、IC 缺数据不判）。

职责边界（对齐 Q103/Q104/Q107/Q109/Q110 取证结论）：

- 本模块是**独立于挖掘 Saga 的治理入口**，不塞成 Saga 第 13 步；触发由外部
  调度/显式命令决定，本模块只做"给一批观察数据，推进因子状态 + 留审计事件"。
- ``FactorLifecycleManager`` 内存 ``_states`` 无 rebuild（类注释明写），所以
  治理入口**从事件流重建在池因子清单**（``FACTOR_STATE_TRANSITION`` 每个 fid
  的最新 to_state），而不是指望新进程里 manager._states 有值。
- 观察数据源（oos_sharpe；oos_ic 真机无来源）由调用方喂，**本模块不伪造数据**。
  oos_ic=None → 走 ``update_state`` 的就绪守卫，禁用 IC 判据、只用 sharpe。
- 跨 run/跨窗口去重沿用 Q109 的 ``observation_ref``：用观察窗的确定性 key
  （fid|window_start|window_end|panel_fingerprint）作 ref。事件 id 不暴露在
  Event 对象上（只有 SQLite 内部 id），故不用它；确定性 key 可 replay 重建。

全部纯逻辑可测；event_log 依赖通过参数注入（不 import 组合根，避免环）。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional

from qledger import events as flow_events
from qledger.memory.factor_memory import FactorState

from qagents.l6_skillstore.oos_observation import (
    ObservationBoundaryError,
    build_observation_payload,
    observation_ref_from_transitions,
)

# "在池待观察"状态：非 RETIRED。CANDIDATE/SHADOW 由 update_state 内部 promote，
# 故也纳入；FSM 守卫负责拒绝非法迁移。
_IN_POOL_STATES = frozenset({
    FactorState.CANDIDATE, FactorState.SHADOW, FactorState.ACTIVE,
    FactorState.WATCH, FactorState.DECAYING, FactorState.DOWNWEIGHT,
})


@dataclass(frozen=True)
class ObservationInput:
    """一次样本外观察（调用方喂，缺 oos_ic 即数据源未就绪）。"""
    fid: str
    window_start: str
    window_end: str
    oos_sharpe: float
    panel_fingerprint: str
    oos_ic: Optional[float] = None


@dataclass
class ReviewOutcome:
    """治理入口单批产出（供审计/测试断言）。"""
    skipped_no_data: List[str]
    skipped_duplicate: List[str]
    advanced: List[Dict[str, Any]]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "skipped_no_data": list(self.skipped_no_data),
            "skipped_duplicate": list(self.skipped_duplicate),
            "advanced": list(self.advanced),
        }


def observation_key(
    *, fid: str, window_start: str, window_end: str,
    panel_fingerprint: str,
) -> str:
    """观察窗确定性 key = observation_ref（可 replay 重建，不依赖事件 id）。"""
    if not fid or not window_start or not window_end or not panel_fingerprint:
        raise ObservationBoundaryError("observation_key 字段不得为空")
    return f"{fid}|{window_start}|{window_end}|{panel_fingerprint}"


def _payload_of(ev) -> Mapping[str, Any]:
    """兼容 Event dataclass（.payload）与裸 dict 两种事件形态。"""
    if isinstance(ev, Mapping):
        return ev.get("payload", {}) or {}
    return getattr(ev, "payload", {}) or {}


def rebuild_in_pool_from_events(
    transitions: List,
) -> Dict[str, str]:
    """从 FACTOR_STATE_TRANSITION 事件重建每个 fid 的最新状态（纯函数）。

    ``transitions`` 是已 query 出来的事件列表（Event 或 dict）。按 append 顺序
    取每个 fid 最后一条的 ``to_state``，筛出在池状态。事件流是事实源，本函数
    不碰 manager._states。
    """
    latest: Dict[str, str] = {}
    for ev in transitions:
        payload = _payload_of(ev)
        fid = payload.get("fid")
        to_state = payload.get("to_state")
        if not fid or not to_state:
            continue
        latest[str(fid)] = str(to_state)
    return {fid: s for fid, s in latest.items() if s in _IN_POOL_STATES}


def review_cycle(
    *,
    manager,
    event_log,
    observations: List[ObservationInput],
    run_id: str,
) -> ReviewOutcome:
    """执行一批因子池观察（append-only，窗口幂等去重）。

    每条观察：
    1. 用确定性 observation_key 作 ref；若已有 transition 用过该 ref → 跳过；
    2. 构造 observation payload（oos_ic 可 None，标 oos_ic_available）并写
       ``FACTOR_OOS_OBSERVATION`` 事件；
    3. 调 ``manager.update_state(fid, oos_sharpe, oos_ic, observation_ref=ref)``。

    ``run_id`` 写入 observation 事件 scope（Q56 per-run 隔离），但不参与去重键
    —— 去重按观察窗，跨 run 同一窗口也是同一次观察（Q109 业务层语义）。
    """
    if not run_id:
        raise ObservationBoundaryError("run_id 不能为空")

    outcome = ReviewOutcome([], [], [])
    transitions = list(event_log.query(flow_events.FACTOR_STATE_TRANSITION))
    used_refs = {
        _payload_of(ev).get("observation_ref")
        for ev in transitions
        if _payload_of(ev).get("observation_ref") is not None
    }

    for obs in observations:
        ref = observation_key(
            fid=obs.fid, window_start=obs.window_start,
            window_end=obs.window_end,
            panel_fingerprint=obs.panel_fingerprint,
        )
        if ref in used_refs:
            outcome.skipped_duplicate.append(obs.fid)
            continue

        payload = build_observation_payload(
            fid=obs.fid, window_start=obs.window_start,
            window_end=obs.window_end, oos_sharpe=obs.oos_sharpe,
            oos_ic=obs.oos_ic, panel_fingerprint=obs.panel_fingerprint,
            run_id=run_id,
        )
        event_log.append(
            flow_events.FACTOR_OOS_OBSERVATION, payload,
            scope={"run_id": run_id},
        )

        before = manager.get_state(obs.fid) if hasattr(manager, "get_state") else None
        manager.update_state(
            obs.fid, obs.oos_sharpe, obs.oos_ic,
            observation_ref=ref,
        )
        after = manager.get_state(obs.fid) if hasattr(manager, "get_state") else None
        outcome.advanced.append({
            "fid": obs.fid,
            "from_state": before.value if hasattr(before, "value") else before,
            "to_state": after.value if hasattr(after, "value") else after,
            "oos_ic_available": obs.oos_ic is not None,
            "observation_ref": ref,
        })
        used_refs.add(ref)
        # 同一批内后续观察用最新 transition 集合（ref 去重已用 used_refs 覆盖，
        # 这里重查仅为重建投影一致性，非必须）。
        transitions = list(event_log.query(flow_events.FACTOR_STATE_TRANSITION))

    return outcome


__all__ = [
    "ObservationInput", "ReviewOutcome", "observation_key",
    "rebuild_in_pool_from_events", "review_cycle",
]
