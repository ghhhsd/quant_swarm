"""
特征注册表（人工审批扩展）。

关键设计：
1. 默认特征库硬编码在 library.py
2. 扩展特征必须走 register()，写入不可变日志
3. 与 InvariantRegistry 同等待遇——新增特征需要审批
"""
from dataclasses import dataclass
from typing import Optional

from quant_swarm.core.features.library import FEATURE_LIBRARY, FeatureSpec
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import FEATURE_REGISTERED

@dataclass
class FeatureRegistration:
    """特征注册记录。"""
    feature_name: str
    feature_type: str
    description: str
    approved_by: str
    event_hash: str


class FeatureRegistry:
    """特征注册表。"""

    def __init__(self, event_log: Optional[EventLog] = None):
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self._custom_features: dict = {}

    def register(self, spec: FeatureSpec,
                 approved_by: str) -> FeatureRegistration:
        """注册新特征（需人工审批）。"""
        if spec.name in FEATURE_LIBRARY:
            raise ValueError(f"特征 {spec.name} 已存在（不能覆盖内置特征）")
        if spec.name in self._custom_features:
            raise ValueError(f"特征 {spec.name} 已注册")

        self._custom_features[spec.name] = spec
        ev = self.event_log.append(FEATURE_REGISTERED, {
            "feature_name": spec.name,
            "feature_type": spec.feature_type,
            "description": spec.description,
            "approved_by": approved_by,
        })
        return FeatureRegistration(
            feature_name=spec.name,
            feature_type=spec.feature_type,
            description=spec.description,
            approved_by=approved_by,
            event_hash=ev.content_hash,
        )

    def get(self, name: str) -> Optional[FeatureSpec]:
        if name in FEATURE_LIBRARY:
            return FEATURE_LIBRARY[name]
        return self._custom_features.get(name)

    def list_all(self) -> dict:
        result = dict(FEATURE_LIBRARY)
        result.update(self._custom_features)
        return result