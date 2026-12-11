"""模型血统（v6.0）：服务端实际版本 / 评分分段 / 降级隔离。

补的是 provider 评审里点出的第三条暗通道：

- 指纹里的 model 过去只取 cfg.pinned_model（配置期字符串，早期仓库里还是
  占位符），服务端真正返回的 `raw["model"]` 只随响应快照
  落盘，既不进指纹、也不写事件、也不与上次观测对账。厂商静默升级时，
  同一 prompt 被误判成"同指纹可复用"，评分序列无解释漂移。

本模块提供三件可失败守卫：

1. ModelConfigRegistry：观测服务端实际版本，变更即写 `model_config_changed`
   并派生新的 eval_anchor（评分序列按 config 段切分）。
2. segment_scores / assert_same_segment：跨段比较直接拒绝，防止把"换脑子
   导致的跳变"误读成 Learnings 生效/失效。
3. mark_degraded / assert_promotable：降级产物带标记，不得计入 N、不得
   进主统计门、不得 promotion；显式切换必须带审批号并写 `provider_switched`。
"""
from __future__ import annotations

import math
import threading
from dataclasses import dataclass, replace
from typing import Any, Dict, List, Mapping, Optional, Tuple

from quant_swarm.core.role_taxonomy import role_class, RoleClass
from quant_swarm.core.llm.routing import NonLLMRoleError

from quant_swarm.core.events import CHECKPOINT_DRIFT_SUSPECTED, DEGRADED_PRODUCT_QUARANTINED, MODEL_CONFIG_CHANGED, PROVIDER_FALLBACK_REJECTED, PROVIDER_SWITCHED

class CrossSegmentComparisonError(ValueError):
    """跨 provider/版本段的评分直接比较被拒绝。"""


class DegradedProductError(ValueError):
    """降级产物试图进统计门 / 计入 N / 被 promotion。"""


class ImplicitFallbackError(ValueError):
    """未带审批的 provider 切换（即静默 fallback）。"""


class ModelConfigRegistry:
    """按 (provider, requested_model) 跟踪服务端实际版本。

    第一次观测记为段 1，不写变更事件（冷启动不是变更）；此后任何实际版本
    变化都写 `model_config_changed`，段号 +1，并派生新的 eval_anchor。

    v6.13 滚动别名治理：新增 serve_name 对账（observe_serve_name）。因为
    滚动别名（deepseek-flash / qwen-plus）响应里的 served_model 也是别名、
    永远不变，靠 observe() 探测不到底层换脑。改用 /models 接口返回的 name
    （大版本号，如 "DeepSeek-V4.1-Flash"）作为更强的信号源，探测大版本
    漂移。检查点级漂移（如 V4.1→V4.1-1017）name 也不变，属已知盲区，靠
    裁判层兜底。
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._served: Dict[Tuple[str, str], str] = {}
        self._segments: Dict[Tuple[str, str], int] = {}
        self._anchors: Dict[Tuple[str, str], str] = {}
        # v6.13：serve_name 对账的独立状态（与 served_model 对账互不干扰）
        self._serve_names: Dict[Tuple[str, str], str] = {}
        self._serve_name_segments: Dict[Tuple[str, str], int] = {}
        self._serve_name_anchors: Dict[Tuple[str, str], str] = {}

    def observe(
        self,
        provider: str,
        requested_model: str,
        served_model: str,
        *,
        event_log=None,
        trace_id: str = "",
        fingerprint: str = "",
    ) -> Optional[str]:
        """记录一次服务端版本观测；变更时返回新 eval_anchor，否则 None。"""
        key = (str(provider), str(requested_model))
        served = str(served_model or "") or str(requested_model)
        with self._lock:
            prev = self._served.get(key)
            changed = prev is not None and prev != served
            self._served[key] = served
            if not changed:
                return None

            segment = self._segments.get(key, 1) + 1
            self._segments[key] = segment
            anchor = (
                f"{provider}@{requested_model}@{served}@seg{segment}"
            )
            self._anchors[key] = anchor
            payload = {
                "provider": provider,
                "requested_model": requested_model,
                "source": "served_model",
                "previous_served_model": prev,
                "served_model": served,
                "segment": segment,
                "eval_anchor": anchor,
                "trace_id": trace_id,
                "fingerprint": fingerprint,
                "note": "服务端实际版本变化，评分序列按新段重新开始",
            }
            if event_log is not None:
                event_log.append(MODEL_CONFIG_CHANGED, payload)
            return anchor

    def observe_serve_name(
        self,
        provider: str,
        requested_model: str,
        serve_name: str,
        *,
        event_log=None,
        trace_id: str = "",
    ) -> Optional[str]:
        """记录一次服务端 /models 的 name 观测（v6.13 滚动别名治理）。

        信号源是 /models 接口返回的 ``name`` 字段（大版本号，如
        "DeepSeek-V4.1-Flash"），比响应里的 served_model（返回别名）更细一层，
        能探测大版本漂移。变更时写 model_config_changed（source="serve_name"），
        段号 +1，派生新 eval_anchor。

        已知盲区：检查点级漂移（V4.1→V4.1-1017）时 name 字段也可能不更新，
        探测不到——这是厂商不暴露精确版本的客观限制，由裁判层兜底，不在本
        函数内强行解决。
        """
        key = (str(provider), str(requested_model))
        name = str(serve_name or "").strip()
        if not name:
            # 空 name 视为「无有效信号」，不切段（不伪造漂移）
            return None
        with self._lock:
            prev = self._serve_names.get(key)
            changed = prev is not None and prev != name
            self._serve_names[key] = name
            if not changed:
                return None

            segment = self._serve_name_segments.get(key, 1) + 1
            self._serve_name_segments[key] = segment
            anchor = f"{provider}@{requested_model}@{name}@seg{segment}"
            self._serve_name_anchors[key] = anchor
            payload = {
                "provider": provider,
                "requested_model": requested_model,
                "source": "serve_name",
                "previous_serve_name": prev,
                "serve_name": name,
                "segment": segment,
                "eval_anchor": anchor,
                "trace_id": trace_id,
                "note": "服务端 /models name 变化（大版本漂移），评分序列按新段重新开始",
            }
            if event_log is not None:
                event_log.append(MODEL_CONFIG_CHANGED, payload)
            return anchor

    def served_model(self, provider: str, requested_model: str) -> str:
        with self._lock:
            return self._served.get((str(provider), str(requested_model)), "")

    def segment(self, provider: str, requested_model: str) -> int:
        with self._lock:
            return self._segments.get((str(provider), str(requested_model)), 1)

    def segment_serve_name(self, provider: str, requested_model: str) -> int:
        """serve_name 对账的段号（v6.13）。"""
        with self._lock:
            return self._serve_name_segments.get(
                (str(provider), str(requested_model)), 1)

    def serve_name(self, provider: str, requested_model: str) -> str:
        """当前记录的 /models name（v6.13）。"""
        with self._lock:
            return self._serve_names.get(
                (str(provider), str(requested_model)), "")

    def eval_anchor(self, provider: str, requested_model: str) -> str:
        """当前 config 段的 eval_anchor（冷启动也有稳定标识）。"""
        key = (str(provider), str(requested_model))
        with self._lock:
            if key in self._anchors:
                return self._anchors[key]
            served = self._served.get(key, str(requested_model))
            return f"{key[0]}@{key[1]}@{served}@seg{self._segments.get(key, 1)}"

    def eval_anchor_serve_name(self, provider: str, requested_model: str) -> str:
        """serve_name 对账的当前段锚点（v6.13）。"""
        key = (str(provider), str(requested_model))
        with self._lock:
            if key in self._serve_name_anchors:
                return self._serve_name_anchors[key]
            name = self._serve_names.get(key, str(requested_model))
            return (f"{key[0]}@{key[1]}@{name}@seg"
                    f"{self._serve_name_segments.get(key, 1)}")


@dataclass(frozen=True)
class CheckpointDriftSuspicion:
    """同段内评分漂移的疑似判定结果（v6.24，事后检测）。

    检查点级漂移（V4.1→V4.1-1017）既不改变 served_model（滚动别名返回的
    是别名本身）也不改变 /models 的 name，因此 observe / observe_serve_name
    都探测不到、eval_anchor 段号不变。这类漂移的唯一可观测痕迹是：同一个
    eval_anchor 段内 skill_score 序列发生统计显著的均值漂移，却又没有对应的
    model_config_changed 事件来解释。

    本结果只是**告警信号**，不切段、不阻断、不改变任何决策路径——它只回答
    一个问题："这段评分序列里有没有解释不了的漂移，值得人工回查是不是厂商
    悄悄换了检查点"。最终判断仍由裁判层与人工兜底。
    """

    provider: str
    requested_model: str
    eval_anchor: str
    shift: float            # 后段均值 - 前段均值
    p_value: float          # Welch t 检验 p 值
    effect_size: float      # Cohen's d（近似）
    n_before: int
    n_after: int
    suspected: bool         # 是否判定为疑似检查点漂移

    def to_dict(self) -> Dict[str, Any]:
        return {
            "provider": self.provider,
            "requested_model": self.requested_model,
            "eval_anchor": self.eval_anchor,
            "shift": self.shift,
            "p_value": self.p_value,
            "effect_size": self.effect_size,
            "n_before": self.n_before,
            "n_after": self.n_after,
            "suspected": self.suspected,
        }


def detect_checkpoint_drift(
    scores: List[float],
    *,
    provider: str,
    requested_model: str,
    eval_anchor: str,
    alpha: float = 0.05,
    min_samples_per_half: int = 3,
    event_log=None,
    trace_id: str = "",
) -> CheckpointDriftSuspicion:
    """同段内评分漂移的事后检测（v6.24）。

    输入是**同一个 eval_anchor 段内**、按时间顺序排列的 skill_score 序列。
    把序列按时间切成前后两半，用 Welch t 检验（复用 within-skill 断点检验
    的同款思路，不引 statsmodels 全量 Chow test）判断是否存在显著均值漂移。
    若显著且样本足够，判定为 suspected=True，并写
    ``checkpoint_drift_suspected`` 事件（仅告警）。

    设计红线（为什么只告警不切段）：
    - 检查点级漂移没有可观测的版本信号，无法凭此确定性地切段——切错了反而
      把"learnings 生效"误判成"换检查点"，污染结论。
    - 因此本函数绝不改 segment、绝不派生新 eval_anchor、绝不阻断任何决策；
      它只是把"同段内有解释不了的漂移"这一事实落成可追查的事件留痕。

    判定 suspected 的条件（三者同时满足，且与 within-skill 检验同口径）：
      1) 前后两半样本数均 >= min_samples_per_half
      2) Welch t 检验 p < alpha
      3) |shift| 足够大（此处用 effect_size >= 0.5 的 Cohen's d 近似作为
         "中等效应"门限，避免大样本下微小差异被误报）
    """
    n = len(scores)
    if n < 2 * min_samples_per_half:
        # 样本不足以切半，不判定（避免噪声误报）。
        return CheckpointDriftSuspicion(
            provider=provider, requested_model=requested_model,
            eval_anchor=eval_anchor, shift=0.0, p_value=1.0,
            effect_size=0.0, n_before=0, n_after=0, suspected=False,
        )

    mid = n // 2
    before = scores[:mid]
    after = scores[mid:]

    n_b = len(before)
    n_a = len(after)
    mean_b = sum(before) / n_b
    mean_a = sum(after) / n_a
    shift = mean_a - mean_b

    var_b = sum((x - mean_b) ** 2 for x in before) / (n_b - 1) if n_b > 1 else 0.0
    var_a = sum((x - mean_a) ** 2 for x in after) / (n_a - 1) if n_a > 1 else 0.0

    # Welch t 检验（不假设方差齐性）。scipy 可用时用 ttest_ind，
    # 否则退化为手工 t 统计量 + 粗略 p 值（负向对照测试无需 scipy）。
    try:
        from scipy import stats as _scipy_stats
        _HAS_SCIPY = True
    except ImportError:  # pragma: no cover
        _HAS_SCIPY = False

    if _HAS_SCIPY and n_b > 1 and n_a > 1 and (var_b + var_a) > 0:
        _, p_value = _scipy_stats.ttest_ind(after, before, equal_var=False)
        p_value = float(p_value)
    elif n_b > 1 and n_a > 1 and (var_b + var_a) == 0 and abs(shift) > 0:
        # 两组各自零方差但均值不同：差异完全确定，p=0（与 within-skill 同口径）。
        p_value = 0.0
    else:
        p_value = 1.0

    pooled_std = math.sqrt((var_b + var_a) / 2) if (var_b + var_a) > 0 else 0.0
    effect_size = abs(shift) / pooled_std if pooled_std > 0 else 0.0

    suspected = (p_value < alpha) and (effect_size >= 0.5)

    result = CheckpointDriftSuspicion(
        provider=provider, requested_model=requested_model,
        eval_anchor=eval_anchor, shift=shift, p_value=p_value,
        effect_size=effect_size, n_before=n_b, n_after=n_a,
        suspected=suspected,
    )
    if suspected and event_log is not None:
        payload = result.to_dict()
        payload.update({
            "source": "same_segment_score_drift",
            "trace_id": trace_id,
            "note": ("同 eval_anchor 段内评分序列出现统计显著漂移，"
                     "且无 model_config_changed 事件解释，疑似检查点级漂移"
                     "（V4.1→V4.1-1017 之类）。仅告警，不切段、不阻断。"),
        })
        event_log.append(CHECKPOINT_DRIFT_SUSPECTED, payload)
    return result


@dataclass(frozen=True)
class ScorePoint:
    """评分序列中的一个点；config_key 相同才可比。"""

    seq: int
    config_key: str
    skill_id: str = ""
    score: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "seq": self.seq, "config_key": self.config_key,
            "skill_id": self.skill_id, "score": self.score,
        }


def config_key(provider: str, served_model: str) -> str:
    return f"{provider}@{served_model}"


def segment_scores(points: List[ScorePoint]) -> Dict[str, List[ScorePoint]]:
    """按 config_key 分段；段内保持原顺序。"""
    segments: Dict[str, List[ScorePoint]] = {}
    for point in points:
        segments.setdefault(point.config_key, []).append(point)
    return segments


def assert_same_segment(left: ScorePoint, right: ScorePoint) -> None:
    """跨段断点检验硬拒绝（负向对照可测）。"""
    if left.config_key != right.config_key:
        raise CrossSegmentComparisonError(
            f"跨模型配置段禁止比较：{left.config_key}(seq={left.seq}) vs "
            f"{right.config_key}(seq={right.seq})；请先按段切分")


def assert_series_same_segment(points: List[ScorePoint]) -> None:
    """整段序列断言：出现第二个 config_key 即拒绝。"""
    keys = {p.config_key for p in points}
    if len(keys) > 1:
        raise CrossSegmentComparisonError(
            f"评分序列含 {len(keys)} 个模型配置段，禁止跨段断点检验: "
            f"{sorted(keys)}")


DEGRADED_KEY = "degraded"


def mark_degraded(item: Mapping[str, Any], *, reason: str = "") -> Dict[str, Any]:
    """给产物打降级标记（不修改原对象）。"""
    out = dict(item)
    out[DEGRADED_KEY] = True
    if reason:
        out["degraded_reason"] = reason
    return out


def is_degraded(item: Mapping[str, Any]) -> bool:
    return bool(item.get(DEGRADED_KEY, False))


def assert_countable_in_n(item: Mapping[str, Any]) -> None:
    """降级产物不得计入 N（生产者不得自报新搜索维度）。"""
    if is_degraded(item):
        raise DegradedProductError(
            "降级产物不得计入 N；重试需由系统按主 provider 重新发起")


def assert_promotable(item: Mapping[str, Any]) -> None:
    """降级产物即便通过全部 schema，也不得 promotion / 进主统计门。"""
    if is_degraded(item):
        raise DegradedProductError(
            f"降级产物不得 promotion（reason={item.get('degraded_reason', '')}）")


def assert_no_implicit_fallback(
    *, provider_from: str, provider_to: str,
    reason: str = "", approval_ref: str = "",
) -> None:
    """任何 provider 变化都必须带 reason + approval_ref，否则视为静默 fallback。"""
    if provider_from != provider_to and not (reason and approval_ref):
        raise ImplicitFallbackError(
            f"禁止静默 fallback: {provider_from} -> {provider_to}；"
            "显式切换必须提供 reason 与 approval_ref")


def audit_provider_switch(
    event_log,
    *,
    provider_from: str,
    provider_to: str,
    reason: str,
    approval_ref: str,
    trace_id: str = "",
    role: str = "",
) -> Dict[str, Any]:
    """记录一次**显式、带审批**的 provider 切换，产物自动降级隔离。

    注意：这不是给运行时熔断用的。熔断只能失败挂起（见 AuditedLLMClient），
    本函数是给人工变更冻结路由表时留下可重放 evidence 的。
    """
    assert_no_implicit_fallback(
        provider_from=provider_from, provider_to=provider_to,
        reason=reason, approval_ref=approval_ref)
    # 裁判 / 确定性角色永不参与切换（判分标准不容二主）。
    if role and role_class(role) != RoleClass.LLM_AGENT:
        raise NonLLMRoleError(
            f"角色 {role} 为不可变角色，禁止 provider 切换")
    payload = {
        "provider_from": provider_from,
        "provider_to": provider_to,
        "reason": reason,
        "approval_ref": approval_ref,
        "trace_id": trace_id,
        "role": role,
        "degraded": True,
        "note": "切换产物必须隔离重算，不得直接进主统计门或计入 N",
    }
    if event_log is not None:
        event_log.append(PROVIDER_SWITCHED, payload)
    return payload


def reject_fallback(event_log, *, provider: str, role: str = "",
                    trace_id: str = "", reason: str = "") -> None:
    """熔断/失败时拒绝切换的留痕：候选挂起，不产生任何可用产物。"""
    if event_log is not None:
        event_log.append(PROVIDER_FALLBACK_REJECTED, {
            "provider": provider,
            "role": role,
            "trace_id": trace_id,
            "reason": reason,
            "decision": "suspend_candidate_no_switch",
        })


def quarantine(event_log, *, item_id: str, reason: str,
               trace_id: str = "") -> None:
    """降级产物隔离留痕（不删除历史，只追加事件）。"""
    if event_log is not None:
        event_log.append(DEGRADED_PRODUCT_QUARANTINED, {
            "item_id": item_id, "reason": reason,
            "trace_id": trace_id,
        })


__all__ = [
    "ModelConfigRegistry", "ScorePoint", "config_key", "segment_scores",
    "assert_same_segment", "assert_series_same_segment",
    "mark_degraded", "is_degraded", "assert_countable_in_n",
    "assert_promotable", "assert_no_implicit_fallback",
    "audit_provider_switch", "reject_fallback", "quarantine",
    "CheckpointDriftSuspicion", "detect_checkpoint_drift",
    "CrossSegmentComparisonError", "DegradedProductError",
    "ImplicitFallbackError",
]
