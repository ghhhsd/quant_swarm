"""
特征构造器（确定性，不经 LLM）。

关键设计：
1. 输入：PanelData（含原始字段）+ 特征名列表
2. 输出：{特征名: 面板矩阵 (T, A)}
3. 缓存：已构造的特征缓存在内存，避免重复计算
4. v3.6：加增量模式（配合 FeatureCache）
"""
from dataclasses import dataclass
from typing import Dict, List, Optional
import numpy as np

from quant_swarm.core.backtest import PanelData
from quant_swarm.core.features.library import FEATURE_LIBRARY, FeatureSpec


@dataclass
class FeaturePanel:
    """特征面板。"""
    features: Dict[str, np.ndarray]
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

    def __init__(self, panel: PanelData,
                 cache: Optional["FeatureCache"] = None):
        self.panel = panel
        self._cache: Dict[str, np.ndarray] = {}
        self._external_cache = cache  # v3.6：外部缓存（磁盘）

    def build(self, feature_names: List[str]) -> FeaturePanel:
        """构造指定特征。

        依赖字段缺失（数据是契约全集的一个子集）时跳过该特征，
        并在 ``skipped`` 中记录——这样 ``build_all`` 在数据源只提供
        部分字段（如只有价量、无财报）时不会崩溃。
        """
        features = {}
        skipped = []
        for name in feature_names:
            if name not in FEATURE_LIBRARY:
                raise ValueError(f"未知特征: {name}")
            spec = FEATURE_LIBRARY[name]
            missing = [f for f in spec.input_fields
                       if f not in self.panel.fields]
            if missing:
                skipped.append((name, missing))
                continue
            if name not in self._cache:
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

    def build_with_cache(self, feature_names: List[str],
                         force_full: bool = False) -> FeaturePanel:
        """
        v3.6：带缓存的构造。

        1. 尝试外部磁盘缓存
        2. 命中则返回
        3. 未命中则全量构造 + 保存
        """
        if self._external_cache is None:
            return self.build(feature_names)

        features = self._external_cache.build_incremental(
            self.panel, feature_names, self, force_full=force_full,
        )
        # 同步到内存缓存
        self._cache.update(features)
        return FeaturePanel(
            features=features,
            feature_names=feature_names,
            source_panel_hash=self.panel.contract_hash,
        )

    def available_features(self) -> List[str]:
        return list(FEATURE_LIBRARY.keys())