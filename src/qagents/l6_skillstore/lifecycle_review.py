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

from qagents.l6_skillstore.factor_lifecycle import FactorLifecycleManager

from qledger import events as flow_events
from qledger.memory.factor_memory import FactorState

from qagents.l6_skillstore.oos_observation import (
    ObservationBoundaryError,
    build_observation_payload,
    observation_ref_from_transitions,
)
from qagents.l6_skillstore.oos_metrics import (
    OOSMetricsError,
    evaluate_factor_oos,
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


@dataclass
class SourceBuildOutcome:
    """从面板构建观察数据的产出（供审计/测试断言）。"""
    observations: List[ObservationInput]
    skipped_no_expression: List[str]
    skipped_eval_error: List[Dict[str, str]]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "observations": [o.__dict__ for o in self.observations],
            "skipped_no_expression": list(self.skipped_no_expression),
            "skipped_eval_error": list(self.skipped_eval_error),
        }


def rebuild_expressions_from_events(events: List) -> Dict[str, str]:
    """从 PROMOTED 事件重建每个 fid 的最新 expression（纯函数）。"""
    expr: Dict[str, str] = {}
    for ev in events:
        payload = _payload_of(ev)
        fid = payload.get("fid") or payload.get("hid")
        expression = payload.get("expression")
        if fid and expression:
            expr[str(fid)] = str(expression)
    return expr


def build_observations_from_panel(
    *,
    event_log,
    panel,
    panel_fingerprint: str,
    window_start: str = "",
    window_end: str = "",
    **metric_kwargs: Any,
) -> SourceBuildOutcome:
    """真实数据源编排：事件流在池因子 + expression + 面板 → 观察输入列表。

    P0 关键闭环（Q111）：此前治理入口只吃调用方喂的指标（无生产来源），本
    函数从事件流重建在池因子、从 PROMOTED 取 expression、用面板算真实 OOS
    指标（sharpe + rank IC），产出可直接喂 ``review_cycle`` 的观察输入。

    - oos_ic 有真值就带真值（触发 Q110 就绪守卫的 IC 判据）；
    - 单个因子无 expression / 求值失败 → 记 skipped，**不伪造指标**；
    - 这是只读旁路，不写事件、不动 VAG、不碰 effect_key。
    """
    outcome = SourceBuildOutcome([], [], [])
    transitions = list(event_log.query(flow_events.FACTOR_STATE_TRANSITION))
    in_pool = rebuild_in_pool_from_events(transitions)
    promoted = list(event_log.query(flow_events.PROMOTED))
    expressions = rebuild_expressions_from_events(promoted)

    for fid, _state in in_pool.items():
        expression = expressions.get(fid)
        if not expression:
            outcome.skipped_no_expression.append(fid)
            continue
        try:
            metrics = evaluate_factor_oos(
                fid=fid, expression=expression, panel=panel,
                panel_fingerprint=panel_fingerprint,
                **metric_kwargs,
            )
        except OOSMetricsError as exc:
            outcome.skipped_eval_error.append(
                {"fid": fid, "error": str(exc)})
            continue
        outcome.observations.append(ObservationInput(
            fid=fid,
            window_start=metrics.window_start or window_start,
            window_end=metrics.window_end or window_end,
            oos_sharpe=metrics.oos_sharpe,
            oos_ic=metrics.oos_ic,
            panel_fingerprint=metrics.panel_fingerprint,
        ))
    return outcome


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
    # Q111 P1：去重锚点必须覆盖「状态未变、不写 transition」的观察。
    # FACTOR_OOS_OBSERVATION 是每次观察必写的审计事件，从它重建窗口 key，
    # 保证高 sharpe/IC 不触发迁移时同窗口仍不重复处理。
    for ev in event_log.query(flow_events.FACTOR_OOS_OBSERVATION):
        p = _payload_of(ev)
        if p.get("fid") and p.get("window_start") and p.get("window_end") \
                and p.get("panel_fingerprint"):
            used_refs.add(observation_key(
                fid=str(p["fid"]), window_start=str(p["window_start"]),
                window_end=str(p["window_end"]),
                panel_fingerprint=str(p["panel_fingerprint"]),
            ))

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


@dataclass(frozen=True)
class ReviewRunResult:
    """治理入口一次运行的完整产出（供审计/测试断言）。"""
    run_id: str
    source: "SourceBuildOutcome"
    review: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "run_id": self.run_id,
            "source": self.source.to_dict(),
            "review": self.review,
        }


def run_review(
    *,
    manager: FactorLifecycleManager,
    event_log,
    panel,
    panel_fingerprint: str,
    run_id: str,
    **metric_kwargs: Any,
) -> ReviewRunResult:
    """纯编排（依赖注入）：真实 OOS 数据源 → 治理 review。

    这是治理命令的可测真相源；CLI 装配（面板/事件库/identity）由 scripts
    入口负责，生产包不 import qops（遵守 qagents 不反向依赖上层）。
    """
    if not run_id:
        raise ValueError("run_id 不能为空")
    if not panel_fingerprint:
        raise ValueError("panel_fingerprint 不能为空（观察必须可追溯产物身份）")

    source = build_observations_from_panel(
        event_log=event_log, panel=panel,
        panel_fingerprint=panel_fingerprint, **metric_kwargs,
    )
    outcome = review_cycle(
        manager=manager, event_log=event_log,
        observations=source.observations, run_id=run_id,
    )
    return ReviewRunResult(
        run_id=run_id, source=source, review=outcome.to_dict(),
    )


__all__ = [
    "ObservationInput", "ReviewOutcome", "SourceBuildOutcome",
    "ReviewRunResult", "observation_key", "rebuild_in_pool_from_events",
    "rebuild_expressions_from_events", "build_observations_from_panel",
    "review_cycle", "run_review",
]
