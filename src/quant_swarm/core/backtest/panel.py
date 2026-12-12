"""面板薄 shim：Panel 本体在中立包 `quant_panel`。

`PanelBuilder`（long→wide pivot）属数据整形，已归生产侧
（`core/data/panel_builder.py`），研究侧不持有。
"""
from quant_panel import Panel

# 研究侧历史类型名，指向同一个值对象。
PanelData = Panel

__all__ = ["Panel", "PanelData"]
