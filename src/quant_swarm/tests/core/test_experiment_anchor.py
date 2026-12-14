"""
实验锚点测试（v2 §2.3）。

约束不变量 + 负向对照：
1. 锚点六字段缺一即拒收（防默认值静默填出同一锚点）。
2. experiment_id = H(六字段 + seed + extra)，确定性且对字段漂移敏感。
3. 任一可漂移维度（provider/model/prompt/data_version/seed）变化 → 锚点键必变。
4. AnchoredScore 缺 experiment_id 即拒收（§2.3「不带该键即拒收」）。
5. 同锚点可比（compare_scores 正常排序）。
6. 跨锚点比较抛 CrossAnchorComparisonError（「分数变好」不被误读为进化信号）。
"""
import pytest

from quant_swarm.core.experiment_anchor import (
    ExperimentAnchor, AnchoredScore,
    assert_same_anchor, compare_scores,
    AnchorFieldMissing, CrossAnchorComparisonError,
)


def _anchor(**overrides):
    kw = dict(
        data_version="hfq-v3",
        code_version="v6.24",
        provider="openai",
        model="gpt-4o",
        prompt_hash="prompt-abc",
        threshold_version="t1",
        seed=42,
    )
    kw.update(overrides)
    return ExperimentAnchor(**kw)


def test_anchor_requires_all_fields():
    for field in ("data_version", "code_version", "provider", "model",
                  "prompt_hash", "threshold_version"):
        with pytest.raises(AnchorFieldMissing):
            _anchor(**{field: ""})


def test_experiment_id_is_deterministic():
    a1 = _anchor()
    a2 = _anchor()
    assert a1.experiment_id == a2.experiment_id


def test_any_drift_changes_anchor():
    base = _anchor().experiment_id
    # 每个可漂移维度单独变化，锚点键都必须变
    drifts = [
        dict(data_version="qfq-v1"),
        dict(code_version="v6.25"),
        dict(provider="anthropic"),
        dict(model="gpt-4o-2024-08-06"),
        dict(prompt_hash="prompt-def"),
        dict(threshold_version="t2"),
        dict(seed=43),
    ]
    for d in drifts:
        assert _anchor(**d).experiment_id != base, f"维度 {d} 漂移未反映进锚点"


def test_provider_and_model_both_in_fingerprint():
    # v6.0 血统：provider + 实际 model 一起进指纹
    a = _anchor(provider="openai", model="gpt-4o")
    b = _anchor(provider="openai", model="gpt-4o-mini")
    assert a.experiment_id != b.experiment_id


def test_anchored_score_requires_experiment_id():
    with pytest.raises(AnchorFieldMissing):
        AnchoredScore(experiment_id="", producer="eval", value=0.5)


def test_compare_same_anchor_orders():
    a = AnchoredScore(experiment_id="exp", producer="eval", value=0.3)
    b = AnchoredScore(experiment_id="exp", producer="eval", value=0.5)
    assert compare_scores(a, b) == -1
    assert compare_scores(b, a) == 1
    assert compare_scores(a, AnchoredScore("exp", "eval", 0.3)) == 0


def test_compare_cross_anchor_rejected():
    a = AnchoredScore(experiment_id="exp-a", producer="eval", value=0.9)
    b = AnchoredScore(experiment_id="exp-b", producer="eval", value=0.1)
    with pytest.raises(CrossAnchorComparisonError):
        compare_scores(a, b)


def test_assert_same_anchor_guard():
    assert_same_anchor("x", "x")  # 不抛
    with pytest.raises(CrossAnchorComparisonError):
        assert_same_anchor("x", "y")
