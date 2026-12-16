"""
因子生命周期状态机（v4.1：从"有进无出"到"有进有出"）。

关键设计：
1. 状态机：active → watch → decaying → downweight → retired
2. 退出依据是样本外/模拟盘收益衰减（不是回测 IC）。
3. 退场事件进 L0 事实层，和晋升事件对称记录谱系。
4. 每个状态转移有明确的判据。

为什么需要：
- 架构有严密的"晋升"，没有因子级的"退出"。
- 市场 regime 切换、因子拥挤、alpha 衰减，这些正是让
  一个曾通过门控的因子变成负贡献的时刻。
- 架构有"衰减监控"，但衰减监控触发什么动作？没写。
- 没有这条退场机，生命周期就是单向阀：池子只进不出，
  迟早塞满"当年通过、如今已死"的因子。
"""
from dataclasses import dataclass
from typing import Dict, List, Optional
import time

from qledger.event_log import SqliteEventLog
from qledger import events as flow_events
# 状态枚举统一到 core.memory，避免投影层与本层的枚举漂移。
from qledger.memory.factor_memory import FactorState


# 状态转移判据（样本外收益衰减驱动）
STATE_TRANSITIONS = {
    FactorState.CANDIDATE: FactorState.SHADOW,
    FactorState.SHADOW: FactorState.ACTIVE,
    FactorState.ACTIVE: FactorState.WATCH,
    FactorState.WATCH: FactorState.DECAYING,
    FactorState.DECAYING: FactorState.DOWNWEIGHT,
    FactorState.DOWNWEIGHT: FactorState.RETIRED,
}


class IllegalTransitionError(ValueError):
    """FSM 非法迁移（跳跃/倒退/复活）。v5.6 批次 A 断言"非法迁移拒绝"。"""


# 显式合法迁移边集合（v5.6 §4：把校验上移到编排层，越权迁移直接拒绝）。
# 说明：
# - 正向链路逐条列出，禁止跳跃（如 CANDIDATE→WATCH）与倒退（WATCH→ACTIVE）。
# - CANDIDATE→ACTIVE 为历史 fast-path（promote 可跳过 shadow），保留兼容
#   但不能再跳到 WATCH/DECAYING/DOWNWEIGHT。
# - 任意状态→RETIRED 为显式退场，合法（retire 的语义）。
# - None→CANDIDATE 为 register 初始化。
LEGAL_TRANSITIONS = frozenset({
    (None, FactorState.CANDIDATE),
    (FactorState.CANDIDATE, FactorState.SHADOW),
    (FactorState.CANDIDATE, FactorState.ACTIVE),   # 历史 fast-path
    (FactorState.SHADOW, FactorState.ACTIVE),
    (FactorState.ACTIVE, FactorState.WATCH),
    (FactorState.WATCH, FactorState.DECAYING),
    (FactorState.DECAYING, FactorState.DOWNWEIGHT),
    (FactorState.DOWNWEIGHT, FactorState.RETIRED),
}) | frozenset(
    (s, FactorState.RETIRED) for s in FactorState
)  # 任意状态允许显式退场


def is_legal_transition(old_state, new_state) -> bool:
    """判断 FSM 迁移是否合法（同状态 no-op 恒合法）。"""
    if old_state == new_state:
        return True
    return (old_state, new_state) in LEGAL_TRANSITIONS


@dataclass
class FactorLifecycleRecord:
    """因子生命周期记录。"""
    fid: str
    current_state: FactorState
    previous_state: Optional[FactorState]
    state_since: float
    oos_sharpe: float             # 样本外 Sharpe
    oos_ic: float                 # 样本外 IC
    capacity_status: str          # 容量状态
    weight_multiplier: float      # 权重乘数（downweight 时 < 1）
    reason: str
    history: List[Dict] = None

    def to_dict(self):
        return {
            "fid": self.fid,
            "current_state": self.current_state.value,
            "previous_state": (self.previous_state.value
                               if self.previous_state else None),
            "state_since": self.state_since,
            "oos_sharpe": self.oos_sharpe,
            "oos_ic": self.oos_ic,
            "capacity_status": self.capacity_status,
            "weight_multiplier": self.weight_multiplier,
            "reason": self.reason,
            "history": self.history or [],
        }


class FactorLifecycleManager:
    """
    因子生命周期管理器。

    用法：
        manager = FactorLifecycleManager()
        record = manager.update_state(
            fid="h_001",
            oos_sharpe=0.15,     # 样本外 Sharpe
            oos_ic=0.01,          # 样本外 IC
            capacity_status="watch",
        )
    """

    def __init__(self, event_log: SqliteEventLog, replay_context=None):
        """``replay_context`` 可选（Q85 §5 第5步 C 类 FSM）；None = 零行为变更。

        注入时是 ``core.effect.state_replay.StateWriteReplayContext``（延迟 import
        避免 effect → l6 → event_log 循环）。

        **FSM 特殊性**：本类无 rebuild（不同于 SkillStore/SessionManager），内存
        ``_states`` 只能靠写口执行推进。因此命中时**保留内存推进、只抑制
        FACTOR_STATE_TRANSITION 的 append**——内存是可丢弃的本地投影，事件流才
        是事实源，重复 append 才是要拦的副作用。幂等键只用 ``(fid, to_state)``，
        reason/oos_*/weight 等描述与观测值由判定层剔除。
        FACTOR_WEIGHT_UPDATED 不进 Effect 索引（Q85/Q87：无稳定身份），但
        READ_ONLY 下由 ``_emit_weight_update`` 统一抑制 append。
        """
        self.event_log = event_log
        self.replay_context = replay_context
        self._states: Dict[str, FactorLifecycleRecord] = {}

    def _state_gate(self, fid: str, target: FactorState):
        """C 类 FSM 写口前置判定（FSM_OP，键 = fid + 目标状态）；off 返回 None。"""
        if self.replay_context is None:
            return None
        from qledger.effect.state_replay import (
            FSM_OP, begin_state_write,
        )
        return begin_state_write(
            self.replay_context, self.event_log,
            op=FSM_OP, scope={},
            params={"fid": fid, "to_state": target.value},
        )

    def _emit_weight_update(self, event_log, fid: str, old_weight: float,
                            weight_multiplier: float, capacity_status: str,
                            reason: str) -> None:
        """FACTOR_WEIGHT_UPDATED 的唯一写口（Q87 边界闭合）。

        纯降权事件没有稳定身份：同一 fid 一轮内可能多次降权、次数由经济性门
        动态决定，内容哈希进 Effect 索引会撞唯一键（Q85 明确排除）。因此不
        给它造键，而是在 READ_ONLY 下直接抑制 append——只读重建本来就不该
        产生新事实；RESUME / off 模式保持原语义与事件形状，零行为变更。
        """
        if self.replay_context is not None:
            from qledger.effect.llm_replay import READ_ONLY
            if self.replay_context.mode == READ_ONLY:
                return
        event_log.append(flow_events.FACTOR_WEIGHT_UPDATED, {
            "fid": fid,
            "from_weight": old_weight,
            "weight_multiplier": weight_multiplier,
            "capacity_status": capacity_status,
            "reason": reason or "capacity-driven reweight",
        })

    @staticmethod
    def _emit_transition(event_log, gate, payload: Dict) -> None:
        """按 gate 决定是否 append FACTOR_STATE_TRANSITION。

        - gate=None（off）：原样 append，零行为变更；
        - 命中：跳过 append（RESUME 的 EFFECT_REPLAYED 已在 gate 内写）；
        - 未命中：把 ``_effect`` 原子并入这同一次 append（无崩溃窗口）。
        """
        if gate is not None and not gate.should_execute:
            return
        if gate is not None and gate.meta is not None:
            from qledger.effect.event_meta import attach_effect
            payload = attach_effect(payload, gate.meta.to_payload())
            event_log.append(flow_events.FACTOR_STATE_TRANSITION, payload,
                             scope=gate.meta.scope)
        else:
            event_log.append(flow_events.FACTOR_STATE_TRANSITION, payload)

    def _transition(self, fid: str, new_state: FactorState,
                    reason: str, oos_sharpe: float = 0.0,
                    oos_ic: float = 0.0,
                    capacity_status: str = "healthy",
                    weight_multiplier: Optional[float] = None,
                    observation_ref: Optional[str] = None,
                    oos_ic_available: Optional[bool] = None
                    ) -> FactorLifecycleRecord:
        """统一状态转移 + 写审计事件（P0：权重随事件落盘）。

        权重变化有两种落点：
        - 伴随状态转移：写入 factor_state_transition.payload.weight_multiplier；
        - 状态不变仅降权（容量衰减驱动）：写 factor_weight_updated，
          保证投影层不漏掉"没换状态但已降权"的事实。
        """
        record = self._states[fid]
        old_state = record.current_state

        # v5.6 批次 A：FSM 校验上移——跳跃/倒退/复活迁移直接拒绝并留痕。
        # 用事件而非静默返回，保证"拒绝"可被断言与审计（可失败断言的生产证据）。
        if old_state != new_state and not is_legal_transition(old_state, new_state):
            reject_payload = {
                "fid": fid,
                "from_state": old_state.value,
                "to_state": new_state.value,
                "reason": reason,
                "rejected_at": time.time(),
            }
            self.event_log.append(flow_events.FACTOR_TRANSITION_REJECTED,
                                  reject_payload)
            raise IllegalTransitionError(
                f"非法迁移 {old_state.value}→{new_state.value} (fid={fid})"
            )

        # C 类 FSM gate（Q85）：仅在真实状态迁移时判定；READ_ONLY 未命中在内存
        # 变更前抛停（零副作用）。命中则保留内存推进、由 _emit_transition 抑制
        # append（FACTOR_WEIGHT_UPDATED 是纯降权、无稳定身份，不进 C 类 Effect
        # 索引；READ_ONLY 由 _emit_weight_update 单独抑制 append）。
        gate = self._state_gate(fid, new_state) if old_state != new_state else None

        old_weight = record.weight_multiplier
        if weight_multiplier is not None:
            record.weight_multiplier = weight_multiplier
        if old_state != new_state:
            record.history.append({
                "state": new_state.value,
                "timestamp": time.time(),
                "oos_sharpe": oos_sharpe,
                "oos_ic": oos_ic,
                "capacity_status": capacity_status,
                "reason": reason,
            })
            record.previous_state = old_state
            record.current_state = new_state
            record.state_since = time.time()
            record.reason = reason
            transition_payload = {
                "fid": fid,
                "from_state": old_state.value,
                "to_state": new_state.value,
                "oos_sharpe": oos_sharpe,
                "oos_ic": oos_ic,
                "capacity_status": capacity_status,
                "weight_multiplier": record.weight_multiplier,
                "reason": reason,
            }
            # Q110：IC 数据源就绪标志。None（未显式传）→ 不写该字段，零行为
            # 变更；显式 True/False → 写 payload 供审计判据统计是否含 IC 判据。
            if oos_ic_available is not None:
                transition_payload["oos_ic_available"] = bool(oos_ic_available)
            # Q109：observation_ref 只进 payload（业务去重），不进 effect_key。
            # 延迟 import 避免 l6_skillstore 包初始化环；off(None) 时原样。
            if observation_ref is not None:
                from qagents.l6_skillstore.oos_observation import (
                    transition_payload_with_ref,
                )
                transition_payload = transition_payload_with_ref(
                    transition_payload, observation_ref)
            self._emit_transition(self.event_log, gate, transition_payload)
        elif weight_multiplier is not None and weight_multiplier != old_weight:
            # 状态未变但权重变了（容量衰减）：独立事件，投影层必须消费。
            # Q87：该事件无稳定身份（次数不定、纯降权），不进 Effect 索引；
            # READ_ONLY 下由统一写口抑制 append，闭合全 Saga 零副作用。
            self._emit_weight_update(self.event_log, fid, old_weight,
                                     weight_multiplier, capacity_status, reason)
        return record

    def transition_to(self, fid: str, target: FactorState,
                      reason: str = "", **kwargs) -> FactorLifecycleRecord:
        """显式 FSM 迁移入口（v5.6 §4：校验上移的唯一调用点）。

        非法迁移写 factor_transition_rejected 事件后抛
        IllegalTransitionError，绝不静默降级。kwargs 透传给 _transition
        （oos_sharpe / oos_ic / capacity_status / weight_multiplier）。
        """
        if fid not in self._states:
            raise IllegalTransitionError(
                f"未注册因子不可迁移: {fid}")
        return self._transition(fid, target, reason, **kwargs)

    def register(self, fid: str,
                 initial_state: FactorState = FactorState.CANDIDATE) -> None:
        """注册因子（默认 CANDIDATE），并写状态事件供投影消费。"""
        if fid in self._states:
            return
        # C 类 FSM gate：register 键=(fid, CANDIDATE)，与 start_shadow 的
        # (fid, SHADOW) 独立。恢复时新实例 _states 为空，仍需抑制重复 append。
        gate = self._state_gate(fid, initial_state)
        self._states[fid] = FactorLifecycleRecord(
            fid=fid,
            current_state=initial_state,
            previous_state=None,
            state_since=time.time(),
            oos_sharpe=0.0,
            oos_ic=0.0,
            capacity_status="healthy",
            weight_multiplier=1.0,
            reason="initial",
            history=[],
        )
        self._emit_transition(self.event_log, gate, {
            "fid": fid, "from_state": None,
            "to_state": initial_state.value,
            "reason": "registered",
        })

    def start_shadow(self, fid: str, started_at: str = "",
                     threshold: float = 0.0) -> None:
        """进入 Shadow 观察期。"""
        if fid not in self._states:
            self.register(fid)
        self._transition(
            fid, FactorState.SHADOW,
            f"shadow started at {started_at}, threshold={threshold}",
        )

    def promote(self, fid: str, reason: str = "shadow passed") -> None:
        """转正为 ACTIVE。"""
        if fid not in self._states:
            self.register(fid)
        self._transition(fid, FactorState.ACTIVE, reason)

    def retire(self, fid: str, reason: str = "") -> None:
        """显式退场（归零写进事件，投影层可见）。"""
        if fid not in self._states:
            self.register(fid)
        self._transition(fid, FactorState.RETIRED, reason,
                         weight_multiplier=0.0)

    def update_state(self, fid: str,
                     oos_sharpe: float,
                     oos_ic: Optional[float] = None,
                     capacity_status: str = "healthy",
                     observation_ref: Optional[str] = None) -> FactorLifecycleRecord:
        """
        更新因子状态。

        判据（全部基于样本外收益衰减）：
        - active → watch：oos_sharpe < 0.3 或 oos_ic < 0.02
        - watch → decaying：oos_sharpe < 0.1 或 oos_ic < 0.005
        - decaying → downweight：连续 3 次检查都是 decaying
        - downweight → retired：oos_sharpe < 0 或容量 REJECT

        oos_ic 数据源就绪守卫（Q110 方案 C）：``None`` 表示样本外 IC 数据
        未就绪（真机链路无真实前瞻收益，见台账 Q110），此时 **IC 判据整条
        禁用**、只用 oos_sharpe 判衰减——绝不把缺数据当 0 喂进去（那会让
        所有 ACTIVE 因子因 ``0 < 0.02`` 被误判 WATCH）。显式传 float 时
        判据与旧版完全一致，零行为变更。事件 payload 记
        ``oos_ic_available`` 供审计判据统计。

        observation_ref（Q109）：可选，来自 factor_oos_observation 事件的 id，
        只写进 FACTOR_STATE_TRANSITION payload 做跨 run 业务去重；**不进
        effect_key**（该键仍只含 run_id+fid+to_state，管单 run 崩溃恢复）。
        off（None）时零行为变更。业务去重守卫由治理入口调用 oos_observation
        模块完成，本方法不擅自跳过迁移。
        """
        if fid not in self._states:
            self.register(fid)

        record = self._states[fid]
        # CANDIDATE/SHADOW 首次进入收益衰减评估时，先视作 ACTIVE 起步；
        # 保留 factor_state_transition 事件，投影层不会出现无来源状态。
        if record.current_state in (FactorState.CANDIDATE, FactorState.SHADOW):
            self.promote(fid, "进入样本外衰减评估")

        old_state = record.current_state

        # Q110：IC 数据源是否就绪。None → 禁用 IC 判据，只用 sharpe。
        ic_ready = oos_ic is not None
        ic_value = float(oos_ic) if ic_ready else float("nan")
        ic_low_02 = ic_ready and ic_value < 0.02
        ic_low_005 = ic_ready and ic_value < 0.005

        # 判定新状态
        new_state = old_state
        weight_multiplier = record.weight_multiplier
        reason = ""

        if old_state == FactorState.ACTIVE:
            if oos_sharpe < 0.3 or ic_low_02:
                new_state = FactorState.WATCH
                reason = (f"oos_sharpe={oos_sharpe:.2f}, "
                          + (f"oos_ic={ic_value:.3f}" if ic_ready
                             else "oos_ic=unavailable"))

        elif old_state == FactorState.WATCH:
            if oos_sharpe < 0.1 or ic_low_005:
                new_state = FactorState.DECAYING
                reason = (f"oos_sharpe={oos_sharpe:.2f}, "
                          + (f"oos_ic={ic_value:.3f}" if ic_ready
                             else "oos_ic=unavailable"))

        elif old_state == FactorState.DECAYING:
            # 连续 3 次 decaying 才降权
            recent_decaying = sum(
                1 for h in (record.history or [])[-3:]
                if h.get("state") == "decaying"
            )
            if recent_decaying >= 2:
                new_state = FactorState.DOWNWEIGHT
                weight_multiplier = 0.5
                reason = "连续 3 次 decaying"

        elif old_state == FactorState.DOWNWEIGHT:
            if oos_sharpe < 0 or capacity_status == "retired":
                new_state = FactorState.RETIRED
                weight_multiplier = 0.0
                reason = f"oos_sharpe={oos_sharpe:.2f}, capacity={capacity_status}"

        # 容量衰减驱动的独立降权
        if capacity_status == "watch" and weight_multiplier > 0.7:
            weight_multiplier = 0.7
        elif capacity_status == "decaying" and weight_multiplier > 0.5:
            weight_multiplier = 0.5

        # 统一转移入口写历史 + 事件（权重随事件落盘）
        # Q110：oos_ic=None 时传 ic_value(nan) 入事件 payload，并置
        # oos_ic_available=False 供审计；判据已在上面用 ic_ready 守卫，
        # nan 只做记录、绝不参与比较（nan<0.02 恒 False，也不会误判）。
        self._transition(
            fid, new_state, reason, oos_sharpe,
            ic_value if ic_ready else None, capacity_status,
            weight_multiplier=weight_multiplier,
            observation_ref=observation_ref,
            oos_ic_available=ic_ready,
        )

        # 更新 record 的观测字段（权重已由 _transition 写入）
        record.oos_sharpe = oos_sharpe
        # Q110：IC 缺数据时保留上次值，不用 None/nan 污染投影；available 标志
        # 已在事件里留痕，投影层据此判断该次判据是否含 IC。
        if ic_ready:
            record.oos_ic = ic_value
        record.capacity_status = capacity_status

        return record

    def get_state(self, fid: str) -> Optional[FactorState]:
        record = self._states.get(fid)
        return record.current_state if record else None

    def apply_capacity_weight(self, fid: str,
                              capacity_weight_multiplier: float,
                              capacity_status: str = "healthy") -> None:
        """v5.x：容量利用率 → 连续权重回写（替代 update_state 的硬编码档位）。

        由经济性硬门（EconomicGate.capacity_weight_multiplier）驱动，
        把连续降权写进 factor_weight_updated 事件，投影层可见。
        """
        record = self._states.get(fid)
        if record is None:
            return
        multiplier = float(max(0.0, min(1.0, capacity_weight_multiplier)))
        self._transition(
            fid, record.current_state, "capacity-driven reweight",
            weight_multiplier=multiplier,
            capacity_status=capacity_status,
        )

    def get_weight_multiplier(self, fid: str) -> float:
        record = self._states.get(fid)
        return record.weight_multiplier if record else 1.0

    def get_active_factors(self) -> List[str]:
        return [fid for fid, r in self._states.items()
                if r.current_state != FactorState.RETIRED]

    def get_retired_factors(self) -> List[str]:
        return [fid for fid, r in self._states.items()
                if r.current_state == FactorState.RETIRED]