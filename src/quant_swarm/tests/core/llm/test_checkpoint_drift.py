"""检查点级漂移事后检测测试（v6.24）。

背景：滚动别名（deepseek-flash）底层从 V4.1-Flash 升级到 V4.1-Flash-1017 时，
served_model 仍返回别名、/models 的 name 也不变，因此 observe / observe_serve_name
都探测不到，eval_anchor 段号不变。这类漂移唯一可观测痕迹是：同一个 eval_anchor
段内 skill_score 序列发生统计显著漂移，却又无 model_config_changed 事件解释。

detect_checkpoint_drift 负责把这个痕迹落成告警事件（checkpoint_drift_suspected），
**仅告警、不切段、不阻断**。最终判断由裁判层与人工兜底。

契约：
1. 正例：同段内评分前后半显著漂移 → suspected=True + 写事件。
2. 负例：评分稳定无漂移 → suspected=False + 不写事件。
3. 边界：样本不足（< 2*min_samples_per_half）→ 不判定、不写事件。
4. 边界：检测不改 segment、不派生新 eval_anchor（无 side effect）。
"""
from __future__ import annotations

from quant_swarm.core.event_log import SqliteEventLog
from quant_swarm.core.llm.model_lineage import (
    ModelConfigRegistry, detect_checkpoint_drift,
)


CHECKPOINT_DRIFT_SUSPECTED = "checkpoint_drift_suspected"
MODEL_CONFIG_CHANGED = "model_config_changed"


def _log() -> EventLog:
    return SqliteEventLog(":memory:")


def test_detect_checkpoint_drift_positive(tmp_path):
    """正例：同段内评分前后半显著漂移 → suspected=True + 写事件。"""
    log = _log()
    # 前 10 个稳定在 0.5 附近，后 10 个跳升到 0.9 附近（效应量远大于 0.5）
    scores = [0.48, 0.50, 0.52, 0.49, 0.51, 0.50, 0.49, 0.51, 0.50, 0.52,
              0.88, 0.90, 0.92, 0.89, 0.91, 0.90, 0.89, 0.91, 0.90, 0.92]
    result = detect_checkpoint_drift(
        scores,
        provider="deepseek",
        requested_model="deepseek-flash",
        eval_anchor="deepseek@deepseek-flash@DeepSeek-V4.1-Flash@seg1",
        event_log=log,
        trace_id="t1",
    )
    assert result.suspected is True
    assert result.effect_size > 0.5
    assert result.p_value < 0.05

    events = [e for e in log.events
              if e.event_type == CHECKPOINT_DRIFT_SUSPECTED]
    assert len(events) == 1
    p = events[0].payload
    assert p["source"] == "same_segment_score_drift"
    assert p["eval_anchor"] == "deepseek@deepseek-flash@DeepSeek-V4.1-Flash@seg1"
    assert p["suspected"] is True


def test_detect_checkpoint_drift_negative_stable_scores():
    """负例：评分稳定无漂移 → suspected=False + 不写事件。"""
    log = _log()
    # 全序列在 0.5 附近小幅抖动，无明显前后漂移
    scores = [0.49, 0.51, 0.50, 0.52, 0.48, 0.50, 0.51, 0.49,
              0.50, 0.52, 0.49, 0.50, 0.51, 0.48, 0.50, 0.49]
    result = detect_checkpoint_drift(
        scores,
        provider="deepseek",
        requested_model="deepseek-flash",
        eval_anchor="deepseek@deepseek-flash@DeepSeek-V4.1-Flash@seg1",
        event_log=log,
    )
    assert result.suspected is False

    events = [e for e in log.events
              if e.event_type == CHECKPOINT_DRIFT_SUSPECTED]
    assert events == []


def test_detect_checkpoint_drift_insufficient_samples():
    """边界：样本不足 → 不判定、不写事件（避免噪声误报）。"""
    log = _log()
    # 只有 4 个样本（< 2 * min_samples_per_half=3 需 6 个）
    result = detect_checkpoint_drift(
        [0.1, 0.9, 0.1, 0.9],
        provider="deepseek",
        requested_model="deepseek-flash",
        eval_anchor="x",
        event_log=log,
    )
    assert result.suspected is False
    assert log.events == []


def test_detect_checkpoint_drift_no_segment_side_effect():
    """边界：检测不改 segment、不派生新 eval_anchor（纯告警，无 side effect）。"""
    log = _log()
    reg = ModelConfigRegistry()
    # 先建立段 1
    reg.observe_serve_name(
        "deepseek", "deepseek-flash", "DeepSeek-V4.1-Flash",
        event_log=log, trace_id="t0")

    scores = [0.48, 0.50, 0.52, 0.49, 0.51, 0.50, 0.49, 0.51, 0.50, 0.52,
              0.88, 0.90, 0.92, 0.89, 0.91, 0.90, 0.89, 0.91, 0.90, 0.92]
    result = detect_checkpoint_drift(
        scores,
        provider="deepseek",
        requested_model="deepseek-flash",
        eval_anchor="deepseek@deepseek-flash@DeepSeek-V4.1-Flash@seg1",
        event_log=log,
    )
    assert result.suspected is True

    # 关键断言：检测告警后，段号仍为 1（没有因告警而切段）
    assert reg.segment_serve_name("deepseek", "deepseek-flash") == 1
    # 且没有产生 model_config_changed（检测不是版本变更，是告警）
    changes = [e for e in log.events
               if e.event_type == MODEL_CONFIG_CHANGED]
    assert changes == []


def test_detect_checkpoint_drift_marginal_effect_not_suspected():
    """边界：显著但效应量不足（< 0.5）→ 不判定（避免大样本微小差异误报）。"""
    log = _log()
    # 前后半均值差很小（约 0.05），即使 t 检验可能显著，效应量也不足
    scores = [0.50] * 30 + [0.55] * 30
    result = detect_checkpoint_drift(
        scores,
        provider="deepseek",
        requested_model="deepseek-flash",
        eval_anchor="deepseek@deepseek-flash@DeepSeek-V4.1-Flash@seg1",
        event_log=log,
    )
    assert result.suspected is False
    assert log.events == []
