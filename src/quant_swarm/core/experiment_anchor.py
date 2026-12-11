"""
实验锚点（白纸设计 v2 §2.3）——评分可比性的一等键。

把 v6.0/v6.7/v6.9/v6.12/v6.13 一连串「版本进指纹 → 切评分段」的补丁，收敛为一个
**实验锚点**：

    experiment_id = H(数据版本, 代码版本, provider + 实际 model,
                      prompt/契约, 阈值版本, seed)

两条硬约束（§2.3）：
1. **任何分数不带该键即拒收**——锚点不是「建议携带」，是不带就写不进去；
2. **跨 experiment_id 的分数不可比**——比较前必须过 `assert_same_anchor`，
   跨锚点比较直接抛异常，而非悄悄比出一个「分数变好了」的假结论。

这是「自主进化」最隐蔽的自我欺骗来源：**分数变好可能只是锚点漂了，不是真的变好。**
§2.3 原话——「切 hfq 后分数变好」会被误读为进化信号，正是 `README.md:340` 要挡的
「换脑子导致分数跳变按 config 段切分」。

实现约束：复用 `core.invariant.compute_hash`（递归规范化 + sha256），零额外依赖。
锚点的每个字段都必须显式提供，缺字段即抛错（防「默认值静默填出同一锚点」）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from quant_swarm.core.invariant.hash import compute_hash


class AnchorFieldMissing(ValueError):
    """锚点关键字段缺失（数据版本/代码版本等），拒绝构造。"""


class CrossAnchorComparisonError(RuntimeError):
    """跨实验锚点的分数被错误比较。"""

    def __init__(self, anchor_a: str, anchor_b: str):
        super().__init__(
            f"跨实验锚点比较被拒绝：{anchor_a[:16]}… ≠ {anchor_b[:16]}…"
            "（分数只在同一锚点下可比，见 v2 §2.3）"
        )
        self.anchor_a = anchor_a
        self.anchor_b = anchor_b


# 锚点必填字段（缺一即拒收，不得静默填默认值）。
REQUIRED_ANCHOR_FIELDS = (
    "data_version",       # 数据版本（含视图指向/口径，见 v2 §3 分歧 3）
    "code_version",       # 代码版本
    "provider",           # provider 名
    "model",              # provider + 实际 model 一起进指纹（v6.0 血统）
    "prompt_hash",        # prompt / 契约哈希
    "threshold_version",  # 阈值版本
)


@dataclass(frozen=True)
class ExperimentAnchor:
    """实验锚点：评分只在同一锚点下可比的一等键。

    字段（§2.3 公式的展开）：
    - data_version:      数据版本（含激活口径视图指向，切 hfq 即换数据版本）
    - code_version:      代码版本
    - provider / model:  provider 与**服务端实际 model** 一起进指纹（v6.0 纪律）
    - prompt_hash:       prompt / 契约哈希
    - threshold_version: 阈值版本
    - seed:              随机种子
    - extra:             其它进指纹的自由字段（可选，进哈希）

    `experiment_id` 是上述字段的递归规范化哈希，构造即固化、不可变（frozen）。
    """

    data_version: str
    code_version: str
    provider: str
    model: str
    prompt_hash: str
    threshold_version: str
    seed: int
    extra: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for f in REQUIRED_ANCHOR_FIELDS:
            v = getattr(self, f)
            if v is None or v == "":
                raise AnchorFieldMissing(
                    f"实验锚点字段 {f} 缺失，拒绝构造（防默认值静默填出同一锚点）"
                )

    @property
    def experiment_id(self) -> str:
        """锚点键：所有可漂移维度的递归规范化哈希。"""
        return compute_hash({
            "data_version": self.data_version,
            "code_version": self.code_version,
            "provider": self.provider,
            "model": self.model,
            "prompt_hash": self.prompt_hash,
            "threshold_version": self.threshold_version,
            "seed": self.seed,
            "extra": self.extra,
        })

    def to_dict(self) -> Dict[str, Any]:
        return {
            "data_version": self.data_version,
            "code_version": self.code_version,
            "provider": self.provider,
            "model": self.model,
            "prompt_hash": self.prompt_hash,
            "threshold_version": self.threshold_version,
            "seed": self.seed,
            "extra": dict(self.extra),
            "experiment_id": self.experiment_id,
        }


def assert_same_anchor(a: str, b: str) -> None:
    """跨锚点比较守卫：两个 experiment_id 不同即抛 CrossAnchorComparisonError。"""
    if a != b:
        raise CrossAnchorComparisonError(a, b)


@dataclass(frozen=True)
class AnchoredScore:
    """带锚点的分数：`experiment_id` 是拒收键，不是可选标签。

    任何分数必须携带 `experiment_id`；不带则构造失败（对应 §2.3「不带该键即拒收」）。
    """

    experiment_id: str
    producer: str
    value: float

    def __post_init__(self) -> None:
        if not self.experiment_id:
            raise AnchorFieldMissing("分数缺少 experiment_id，拒收（v2 §2.3）")


def compare_scores(a: AnchoredScore, b: AnchoredScore) -> int:
    """同锚点下比较两个分数；跨锚点抛 CrossAnchorComparisonError。

    返回 -1 / 0 / 1，表示 a 与 b 的关系（< / == / >）。
    """
    assert_same_anchor(a.experiment_id, b.experiment_id)
    if a.value < b.value:
        return -1
    if a.value > b.value:
        return 1
    return 0
