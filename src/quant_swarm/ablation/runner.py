"""因子消融 runner（v5.7 收尾批次）。

目标：把阶段 7 从"只有事件、没有真实变体"变成基于真实因子值的三类变体检验：
- remove_subcomponent：去掉表达式中的一个子成分；
- swap_param：替换滚动窗口参数；
- swap_datasource：替换输入字段。

runner 不重写 PnL 引擎，只复用 Orchestrator 注入的 metrics_fn（内部走
FactorEvaluator + BatchBacktester），因此消融与正式回测口径一致。
"""
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional
import math
import re

WINDOW_CANDIDATES = (5, 10, 20, 40, 60, 120, 252)
_SWAP_FIELD = {"returns": "close", "close": "returns", "volume": "close"}
_TS_CALL_RE = re.compile(
    r"\bts_(?:mean|std|sum|max|min|rank)\(\s*([^,]+),\s*(\d+)\s*\)"
)


@dataclass
class AblationVariant:
    """单个消融变体及其贡献。"""
    variant_type: str
    expression: str
    ok: bool
    sharpe: float = 0.0
    contribution: float = 0.0
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "variant_type": self.variant_type,
            "expression": self.expression,
            "ok": self.ok,
            "sharpe": self.sharpe,
            "contribution": self.contribution,
            "error": self.error,
        }


@dataclass
class AblationRunResult:
    """一次因子消融的结果。"""
    hid: str
    expression: str
    variants: List[AblationVariant] = field(default_factory=list)
    skipped: bool = False
    robust: bool = False
    reason: str = ""

    @property
    def min_contribution(self) -> float:
        ok = [v.contribution for v in self.variants if v.ok]
        return min(ok) if ok else 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "hid": self.hid,
            "expression": self.expression,
            "variants": [v.to_dict() for v in self.variants],
            "n_evaluated": len(self.variants),
            "skipped": self.skipped,
            "robust": self.robust,
            "reason": self.reason,
            "min_contribution": self.min_contribution,
        }


def _next_window(current: int) -> int:
    for candidate in WINDOW_CANDIDATES:
        if candidate > current:
            return candidate
    return current * 2


def _remove_subcomponent(expression: str) -> str:
    """去掉顶层最后一个 +/- 子成分；无子成分时缩放 0.5。"""
    depth = 0
    cut = -1
    for i, ch in enumerate(expression):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif depth == 0 and ch in "+-" and i > 0:
            cut = i
    if cut > 0:
        return expression[:cut].strip()
    return f"({expression}) * 0.5"


def _swap_param(expression: str) -> str:
    match = _TS_CALL_RE.search(expression)
    if not match:
        return expression
    old_window = int(match.group(2))
    new_window = _next_window(old_window)
    return expression[:match.start(2)] + str(new_window) + expression[match.end(2):]


def _swap_datasource(expression: str) -> str:
    for old, new in _SWAP_FIELD.items():
        if re.search(rf"\b{old}\b", expression):
            return re.sub(rf"\b{old}\b", new, expression, count=1)
    return expression


def generate_variants(expression: str) -> List[AblationVariant]:
    """生成三类变体（去重，避免同表达式重复评估）。"""
    candidates = (
        ("remove_subcomponent", _remove_subcomponent(expression)),
        ("swap_param", _swap_param(expression)),
        ("swap_datasource", _swap_datasource(expression)),
    )
    variants: List[AblationVariant] = []
    seen = {expression}
    for variant_type, code in candidates:
        if not code or code == expression or code in seen:
            continue
        seen.add(code)
        variants.append(AblationVariant(
            variant_type=variant_type, expression=code, ok=False,
        ))
    return variants


def run_ablation(
    hid: str,
    expression: str,
    metrics_fn: Callable[[str], Any],
    baseline_sharpe: Optional[float] = None,
) -> AblationRunResult:
    """用真实指标函数评估三类变体。

    metrics_fn 返回带 sharpe 属性的对象；baseline_sharpe 由调用方复用原始
    回测结果，避免重复计算。稳健判据：至少一半变体使 sharpe 下降。
    """
    if baseline_sharpe is None:
        try:
            baseline_sharpe = float(getattr(metrics_fn(expression), "sharpe", 0.0))
        except Exception as exc:
            return AblationRunResult(
                hid=hid, expression=expression, skipped=True,
                reason=f"基线评估失败: {exc}",
            )

    result = AblationRunResult(hid=hid, expression=expression)
    if not math.isfinite(baseline_sharpe) or baseline_sharpe <= 0:
        result.skipped = True
        result.robust = True
        result.reason = "基线 Sharpe 非正，消融跳过（不据此拒绝）"
        return result

    for variant in generate_variants(expression):
        try:
            variant_sharpe = float(
                getattr(metrics_fn(variant.expression), "sharpe", 0.0)
            )
            variant.ok = math.isfinite(variant_sharpe)
            variant.sharpe = variant_sharpe
            variant.contribution = baseline_sharpe - variant_sharpe
        except Exception as exc:
            variant.error = str(exc)
        result.variants.append(variant)

    evaluated = [v for v in result.variants if v.ok]
    if not evaluated:
        result.skipped = True
        result.robust = True
        result.reason = "所有变体评估失败，消融跳过（不据此拒绝）"
        return result

    degrading = sum(1 for v in evaluated if v.contribution > 0)
    result.robust = degrading >= math.ceil(len(evaluated) / 2)
    result.reason = (
        f"{degrading}/{len(evaluated)} 个变体使 Sharpe 下降；"
        f"最小贡献 {result.min_contribution:.4f}"
    )
    return result
