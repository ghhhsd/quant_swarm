"""计数守卫（中立包）：什么面板可以计入 N / 进基线 / 晋升。"""
from quant_panel.artifact import Provenance
from quant_panel.errors import ExploratoryArtifactError
from quant_panel.panel import Panel


def assert_countable(panel: Panel) -> None:
    """研究侧计数前的硬门：必须是已发布且带产物身份的面板。

    探索态产物（临时 join / 试新字段）不得计入 N；无产物身份的面板
    （未经产物边界交付）同样不得计数——否则解耦边界形同虚设。
    """
    if panel.provenance != Provenance.PUBLISHED:
        raise ExploratoryArtifactError(
            f"探索态产物不得计入 N（provenance={panel.provenance}）"
        )
    if not panel.artifact_id:
        raise ExploratoryArtifactError(
            "面板无产物身份（artifact_id 为空），不得计入 N"
        )
