"""只读面板读取抽象（中立包）。

研究侧只依赖这个抽象：没有路径、没有源身份、没有 join、没有 latest。
实现由生产侧提供，并由组合根显式注入。
"""
from abc import ABC, abstractmethod
from typing import Optional, Sequence, Tuple

from quant_panel.panel import Panel


class PanelReader(ABC):
    """按 (name, version) 打开产物的只读接口。"""

    @abstractmethod
    def open(self, name: str, version: str, *,
             columns: Optional[Sequence[str]] = None,
             start_date: Optional[str] = None,
             end_date: Optional[str] = None) -> Panel:
        """打开钉死版本的产物。

        version 无默认值：研究侧不允许读 latest。产物不存在、口径与读取方
        契约不符一律硬失败（ArtifactNotFound / CaliberMismatch）。
        """

    @abstractmethod
    def list_versions(self, name: str) -> Tuple[str, ...]:
        """列出某逻辑名下的全部已发布版本。"""
