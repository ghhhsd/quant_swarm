"""中立包错误类型（生产侧与研究侧共用）。

这些错误表达「边界被破坏」而非「数据有问题」：
产物缺失、版本未钉、产物被改写、口径不符、探索态产物被当成正式数据计数。
全部硬失败，不提供回退路径。
"""


class PanelError(Exception):
    """中立包错误基类。"""


class ArtifactNotFound(PanelError):
    """请求的产物（或版本）不存在。"""


class VersionNotPinned(PanelError):
    """未钉版本：研究侧不允许读 latest / 默认版本。"""


class ArtifactImmutable(PanelError):
    """产物 write-once：同 (name, version) 不允许重复写入。"""


class CaliberMismatch(PanelError):
    """产物口径/契约与读取方契约不一致。"""


class ExploratoryArtifactError(PanelError):
    """探索态产物（或无产物身份的面板）不得计入 N / 进基线 / 晋升。"""


class AnonymousPanelError(PanelError):
    """面板无产物身份：任何研究通道都不得进入（边界不可绕过）。"""


class ResearchModeViolation(PanelError):
    """研究模式声明非法或与产物 / 入口能力不一致（显式拒绝，不静默纠正）。"""


class ArtifactPinned(PanelError):
    """产物被钉住，不得回收。"""
