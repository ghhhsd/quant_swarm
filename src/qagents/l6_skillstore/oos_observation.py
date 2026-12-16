"""L6 样本外观察锚点：observation_ref 的业务层去重与 run 边界守卫（Q109）。

职责分层（不要混）：

- **effect_key**（``qledger.effect.state_replay``）：单 run 内崩溃恢复幂等，
  键 = run_id + fid + to_state。观测值（oos_sharpe/oos_ic）故意不在键里。
- **本模块**：跨 run 的业务观察窗去重。每个观察窗落一条
  ``factor_oos_observation`` 事件，其 events.id 作为 ``observation_ref``
  回写进 ``FACTOR_STATE_TRANSITION``。同一 observation_ref 已产生过迁移
  就不处理第二次；换了新窗口（新 ref）必须正常迁移。
- **run 边界**：一个 run_id 只允许绑定一个 observation_ref——否则同一 run
  内串行跑多个窗口会撞 effect_key（触发 Q109 描述的真实撞键场景）。

本模块全部是纯函数（只读事件列表 / 只构造 dict），不碰 event_log、不改
effect_key，便于负向对照测试直接喂事件序列。
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional

from qledger import events as flow_events

# 观察事件 payload 的必需键——缺一即拒绝落事件（无隐式补全）。
OBSERVATION_REQUIRED_FIELDS = (
    "fid", "window_start", "window_end",
    "oos_sharpe", "oos_ic", "panel_fingerprint",
)


class ObservationBoundaryError(ValueError):
    """run 边界或观察窗去重被违反——拒绝处理，不由调用方吞掉。"""


def build_observation_payload(
    *,
    fid: str,
    window_start: str,
    window_end: str,
    oos_sharpe: float,
    oos_ic: Optional[float] = None,
    panel_fingerprint: str,
    run_id: Optional[str] = None,
) -> Dict[str, Any]:
    """构造 ``factor_oos_observation`` 事件的 payload（纯函数）。

    必填字段齐全才产出；数值强制 float、字符串强制非空，避免"看着有值
    实际 None"喂进后续判据。run_id 可选，写入 payload 的 scope 保留键由
    调用方 append(scope=...) 决定，这里只放业务字段。

    Q110 方案 C：``oos_ic=None`` 表示样本外 IC 数据源未就绪（真机链路无
    真实前瞻收益），此时 payload 写 ``oos_ic=None`` +
    ``oos_ic_available=False``，治理入口据此只用 oos_sharpe 判据，**绝不
    把缺数据当 0**。显式传 float 时 oos_ic_available=True，零行为变更。
    """
    payload: Dict[str, Any] = {
        "fid": str(fid),
        "window_start": str(window_start),
        "window_end": str(window_end),
        "oos_sharpe": float(oos_sharpe),
        "oos_ic": float(oos_ic) if oos_ic is not None else None,
        "panel_fingerprint": str(panel_fingerprint),
        "oos_ic_available": oos_ic is not None,
    }
    for key in OBSERVATION_REQUIRED_FIELDS:
        value = payload[key]
        # Q110：oos_ic 允许 None（数据源未就绪），其余必填字段不得为空。
        if key == "oos_ic" and value is None:
            continue
        if isinstance(value, str) and not value:
            raise ObservationBoundaryError(
                f"观察事件字段 {key} 不能为空")
    if run_id is not None:
        if not str(run_id):
            raise ObservationBoundaryError("run_id 不能为空字符串")
        payload["run_id"] = str(run_id)
    return payload


def observation_ref_from_transitions(
    transitions: List[Mapping[str, Any]],
    observation_ref: str,
) -> bool:
    """业务层去重：已有 FACTOR_STATE_TRANSITION 是否用过该 observation_ref。

    只读 EVENT 列表（已 query 出来的 transition 事件），不碰 event_log。
    """
    if not observation_ref:
        raise ObservationBoundaryError("observation_ref 不能为空")
    for ev in transitions:
        if ev.get("payload", {}).get("observation_ref") == observation_ref:
            return True
    return False


def assert_run_observation_boundary(
    transitions: List[Mapping[str, Any]],
    *,
    run_id: str,
    observation_ref: str,
) -> None:
    """守卫：一个 run_id 只允许绑定一个 observation_ref（Q109 第③条）。

    已有同一 run_id 且 ref 不同 → 拒绝；同一 run_id 同一 ref → 幂等重跑允许，
    由 observation_ref_from_transitions 决定后续跳过。新 run_id → 通过。
    """
    if not run_id:
        raise ObservationBoundaryError("run_id 不能为空（per-run 隔离 Q56）")
    if not observation_ref:
        raise ObservationBoundaryError("observation_ref 不能为空")
    for ev in transitions:
        payload = ev.get("payload", {})
        scope = payload.get("_scope", {}) or {}
        if scope.get("run_id") != run_id:
            continue
        bound = payload.get("observation_ref")
        if bound is not None and bound != observation_ref:
            raise ObservationBoundaryError(
                f"run_id={run_id!r} 已绑定 observation_ref={bound!r}，"
                f"拒绝再处理 {observation_ref!r}（一个 run 只处理一个观察窗）")


def transition_payload_with_ref(
    payload: Mapping[str, Any],
    observation_ref: Optional[str],
) -> Dict[str, Any]:
    """把 observation_ref 并入 FACTOR_STATE_TRANSITION payload（纯函数）。

    observation_ref=None → 原样返回（向后兼容：off 模式/未接线路径零行为变更）。
    """
    out = dict(payload)
    if observation_ref is not None:
        if not str(observation_ref):
            raise ObservationBoundaryError("observation_ref 不能为空字符串")
        out["observation_ref"] = str(observation_ref)
    return out


__all__ = [
    "OBSERVATION_REQUIRED_FIELDS", "ObservationBoundaryError",
    "build_observation_payload", "observation_ref_from_transitions",
    "assert_run_observation_boundary", "transition_payload_with_ref",
]
