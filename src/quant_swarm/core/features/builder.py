"""
特征构造器（确定性，不经 LLM）。

关键设计：
1. 输入：PanelData（含原始字段）+ 特征名列表
2. 输出：{特征名: 面板矩阵 (T, A)}
3. 缓存：已构造的特征缓存在内存，避免重复计算
"""
from dataclasses import dataclass, field
from typing import Dict, List, Set, Optional
import numpy as np

from core.backtest import PanelData
from core.features.library import FEATURE_LIBRARY, FeatureSpec


@dataclass
class FeaturePanel:
    """特征面板。"""
    features: Dict[str, np.ndarray]     # 特征名 → (T, A)
    feature_names: List[str]
    source_panel_hash: str

    def get(self, name: str) -> np.ndarray:
        if name not in self.features:
            raise KeyError(f"特征 {name} 不存在")
        return self.features[name]

    def to_dict(self):
        return {
            "n_features": len(self.features),
            "feature_names": self.feature_names,
            "source_panel_hash": self.source_panel_hash,
        }


class FeatureBuilder:
    """特征构造器。"""

    def __init__(self, panel: PanelData):
        self.panel = panel
        self._cache: Dict[str, np.ndarray] = {}

    def build(self, feature_names: List[str]) -> FeaturePanel:
        """构造指定特征。"""
        features = {}
        for name in feature_names:
            if name not in FEATURE_LIBRARY:
                raise ValueError(f"未知特征: {name}")
            if name not in self._cache:
                spec = FEATURE_LIBRARY[name]
                self._cache[name] = spec.compute_fn(self.panel.fields)
            features[name] = self._cache[name]

        return FeaturePanel(
            features=features,
            feature_names=list(features.keys()),
            source_panel_hash=self.panel.contract_hash,
        )

    def build_all(self) -> FeaturePanel:
        """构造所有特征。"""
        return self.build(list(FEATURE_LIBRARY.keys()))

    def available_features(self) -> List[str]:
        return list(FEATURE_LIBRARY.keys())