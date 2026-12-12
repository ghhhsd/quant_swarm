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


class DataChangedError(PanelError):
    """重放窗口内 fused 数据与实验声明的指纹不符（A′/Q32）。

    历史数据变了不试图复现（Q7/Q5.1.1），直接抛本错误——它本身就是审计
    痕迹（Q9 不发独立事件）。单值指纹口径（Q32）：payload 只带期望/实际
    指纹与窗口，无分区级定位。判据绑窗口内历史分区 checksum（Q11），
    正常每日新增（窗口外新分区）不触发。

    builder_version 变更也抛本错误（Q27 语义扩展：输入或变换逻辑变了），
    此时两个指纹可能相同，差异体现在 message。
    """

    def __init__(self, expected_fingerprint: str = "",
                 actual_fingerprint: str = "", window=None,
                 message: str = "") -> None:
        self.expected_fingerprint = expected_fingerprint
        self.actual_fingerprint = actual_fingerprint
        self.window = tuple(window) if window else ()
        super().__init__(message or self._default_message())

    def _default_message(self) -> str:
        window = f"窗口 {self.window}" if self.window else "未声明窗口"
        return (f"fused 数据口径已变更（{window}）："
                f"期望指纹 {self.expected_fingerprint or '<空>'}，"
                f"实际指纹 {self.actual_fingerprint or '<空>'}；"
                "历史数据变了无法复现，本次重放中止")
