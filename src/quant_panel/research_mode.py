"""研究运行模式（中立包）：探索态与正式态的双态门控。

为什么需要：探索通道（临时 join / 试新字段）必须**可跑但不计数**。若一律拒绝，
研究侧只能绕过产物边界自造数据；若不声明模式，探索态结果会静默混进 N / 基线 / 晋升。

规则不对称：FORMAL 是可计数方向，必须严格（只吃已发布产物）；EXPLORATORY 是
安全方向（不可计数），用已发布产物做探索只是降级使用，不污染 N。
"""
from dataclasses import dataclass
from enum import Enum
import hashlib
import json

from quant_panel.artifact import Provenance
from quant_panel.errors import (
    AnonymousPanelError, ExploratoryArtifactError, ResearchModeViolation,
)
from quant_panel.panel import Panel


class ResearchMode(str, Enum):
    """研究运行模式：只有正式态与探索态两态，无「自动」第三态。"""

    FORMAL = "formal"
    EXPLORATORY = "exploratory"


@dataclass(frozen=True)
class ResearchRun:
    """冻结的模式声明（进事件与锚点，防止「同样配置不同解释」）。"""

    mode: ResearchMode
    note: str = ""

    def __post_init__(self):
        if not isinstance(self.mode, ResearchMode):
            raise ResearchModeViolation(
                f"mode 必须是 ResearchMode 枚举，实际 "
                f"{type(self.mode).__name__}；禁止用裸字符串隐式切换模式"
            )

    def fingerprint(self) -> str:
        payload = {"mode": self.mode.value, "note": self.note}
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()[:16]

    def to_dict(self) -> dict:
        return {
            "mode": self.mode.value,
            "note": self.note,
            "fingerprint": self.fingerprint(),
        }


def assert_mode_consistent(mode: ResearchMode, panel: Panel) -> None:
    """声明的模式与产物必须自洽，否则显式拒绝（不做静默纠正/降级）。"""
    if not isinstance(mode, ResearchMode):
        raise ResearchModeViolation(
            f"mode 必须是 ResearchMode 枚举，实际 {type(mode).__name__}；"
            "禁止用裸字符串隐式切换模式"
        )
    if not panel.artifact_id:
        raise AnonymousPanelError(
            "面板无产物身份（artifact_id 为空）：任何研究通道都不得进入"
        )
    if mode is ResearchMode.FORMAL and panel.provenance != Provenance.PUBLISHED:
        raise ExploratoryArtifactError(
            f"探索态产物不得进入正式研究（provenance={panel.provenance}）"
        )
