"""黄金用例基线对比（v5.7 E3）：Learnings 转正前的客观回归闸门。

设计纪律：
1. 基线来自冻结的 eval_anchor.baseline（spec.yaml 契约层，不可自动改）。
2. 指标是确定性的（compile_pass_rate / schema_pass_rate / ablation_robustness），
   不依赖 LLM 主观评分——这是"进化不沦为自我叙事"的客观手段。
3. 任一 declared metric 相比基线不升反降 → 撤回（负向对照可测）。
4. 本模块只做"判定"，写事件由 PromptGate 负责。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from quant_swarm.core.skill.spec import SkillSpec


@dataclass(frozen=True)
class BaselineResult:
    """黄金用例基线对比结果。"""
    passed: bool
    skill_id: str
    baseline: str
    metrics: Dict[str, float]
    regressed: Tuple[str, ...]
    detail: str = ""

    def to_dict(self) -> Dict[str, object]:
        return {
            "passed": self.passed, "skill_id": self.skill_id,
            "baseline": self.baseline, "metrics": dict(self.metrics),
            "regressed": list(self.regressed), "detail": self.detail,
        }


def compare_to_baseline(
    spec: SkillSpec,
    observed: Dict[str, float],
    *,
    tolerance: float = 1e-9,
    baseline_values: Optional[Dict[str, float]] = None,
) -> BaselineResult:
    """对比观测指标与黄金用例基线。

    - spec 无可用 eval_anchor → 拒绝（准入失败，not passed）；
    - declared metrics 缺失 → 视为回归（保守，fail-closed）；
    - 任一指标 observed < 基线声明值 → 回归。

    注意：基线阈值从 spec.eval_anchor 的 metrics 声明派生。当前 golden_cases.yaml
    的性质断言（compile_pass / schema_pass 等）映射为 0/1 通过率；传入的 observed
    由调用方（PromptGate 注入的 evaluator）从确定性执行结果计算。
    """
    anchor = spec.eval_anchor
    if anchor is None or not anchor.is_actionable():
        return BaselineResult(
            passed=False, skill_id=spec.skill_id,
            baseline=anchor.baseline if anchor else "",
            metrics=dict(observed), regressed=("__no_eval_anchor__",),
            detail="缺少可用 eval_anchor，无法做基线回归检查",
        )
    baselines = baseline_values if baseline_values is not None \
        else _parse_baseline_values(anchor)
    regressed: List[str] = []
    for metric in anchor.metrics:
        obs = observed.get(metric)
        base = baselines.get(metric)
        if obs is None or base is None:
            # 保守：缺数据视为回归（无法证明不退化 → 不放行）
            regressed.append(metric)
            continue
        if float(obs) + tolerance < float(base):
            regressed.append(metric)
    return BaselineResult(
        passed=not regressed, skill_id=spec.skill_id,
        baseline=anchor.baseline, metrics=dict(observed),
        regressed=tuple(regressed),
        detail="全部指标不低于基线" if not regressed else
               f"指标回归: {', '.join(regressed)}",
    )


def _parse_baseline_values(anchor) -> Dict[str, float]:
    """从 eval_anchor 派生基线阈值。

    golden_cases.yaml 性质断言的通过率基线默认 1.0（黄金用例必须通过）；
    baseline 字符串（如 "v1@frozen"）只作标识，不编码阈值。
    调用方可通过 anchor 扩展字段覆盖；此处提供确定性默认。
    """
    values: Dict[str, float] = {}
    for metric in anchor.metrics:
        if metric.endswith("_rate") or metric.endswith("_pass") \
                or metric in ("ablation_robustness",):
            values[metric] = 1.0
        else:
            values[metric] = 0.0
    return values


def assert_no_regression(
    spec: SkillSpec, observed: Dict[str, float],
) -> BaselineResult:
    """断言版本：回归则抛 ValueError（供需要硬失败的调用点）。"""
    result = compare_to_baseline(spec, observed)
    if not result.passed:
        raise ValueError(f"基线回归: {result.detail}")
    return result
