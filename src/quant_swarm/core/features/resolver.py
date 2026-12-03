"""
特征解析器（v5.6：FeatureBuilder 接入 L1 因子生成）。

关键设计：
1. 单一职责：把"因子表达式引用的标识符"拆分为「原始字段」与「已注册特征」，
   对后者用 FeatureBuilder 构造出真实特征数组，供 DSL 执行环境注入。
2. 不重复实现特征计算逻辑——只编排 FeatureBuilder（确定性、不经 LLM）。
3. 特征名的合法性唯一判定是 FEATURE_LIBRARY 键集；FEATURE_DTYPES、
   EXTENDED_ALLOWED_FIELDS 都从它派生，不重复硬编码。

为什么需要：
- DSL 白名单 EXTENDED_ALLOWED_FIELDS 已允许特征名，但执行环境 RestrictedEnv
  只注入原始字段，eval("skewness_20") 会 NameError。
- 本模块把 FeatureBuilder 构造出的特征面板桥接进执行环境，闭合"白名单合法
  → 可求值"的真空带。
"""
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Set, Tuple

import numpy as np

from quant_swarm.core.backtest import PanelData
from quant_swarm.core.features.library import FEATURE_LIBRARY, FEATURE_NAMES
from quant_swarm.core.features.builder import FeatureBuilder


# 特征统一为 float64 面板（与 FeatureSpec.feature_type 的"机制族"正交）。
FEATURE_DTYPES: Dict[str, str] = {
    name: "float64" for name in FEATURE_NAMES
}


@dataclass
class ResolveResult:
    """特征解析结果。"""
    features: Dict[str, np.ndarray]          # 已构造特征数组 {name: (T, A)}
    fields: Set[str]                          # 剩余未被识别为特征的标识符（原始字段）
    resolved_names: List[str]                 # 成功解析的特征名（有序）
    skipped: List[Tuple[str, List[str]]]      # 依赖字段缺失而跳过的 (特征名, 缺失字段)

    def to_dict(self):
        return {
            "n_features": len(self.features),
            "resolved_names": self.resolved_names,
            "fields": sorted(self.fields),
            "skipped": [{"feature": n, "missing": m}
                        for n, m in self.skipped],
        }


def is_feature(name: str) -> bool:
    """判断标识符是否为已注册特征名。"""
    return name in FEATURE_LIBRARY


def split_fields_and_features(identifiers: Iterable[str]) -> Tuple[Set[str], Set[str]]:
    """
    把标识符集合拆分为「特征名」与「字段名」。

    判定标准（单一真相源）：在 FEATURE_LIBRARY 键集内 → 特征；否则 → 字段。
    """
    feature_names = set()
    field_names = set()
    for ident in identifiers:
        if ident in FEATURE_LIBRARY:
            feature_names.add(ident)
        else:
            field_names.add(ident)
    return field_names, feature_names


class FeatureResolver:
    """
    特征解析器。

    用法：
        resolver = FeatureResolver(panel)
        result = resolver.resolve({"skewness_20", "returns"})
        # result.features -> {"skewness_20": (T, A)}
        # result.fields   -> {"returns"}
    """

    def __init__(self, panel: PanelData,
                 builder: Optional[FeatureBuilder] = None):
        self.panel = panel
        self._builder = builder or FeatureBuilder(panel)

    def resolve(self, identifiers: Iterable[str]) -> ResolveResult:
        """
        解析标识符集合：特征名 → 构造特征数组；字段名 → 归入 fields。

        identifiers 通常是因子表达式的 used_fields（ast 层已保证这些名字
        要么是契约字段、要么是已注册特征；这里再做一次防御性拆分）。
        """
        field_names, feature_names = split_fields_and_features(identifiers)

        features: Dict[str, np.ndarray] = {}
        skipped: List[Tuple[str, List[str]]] = []
        resolved_names: List[str] = []

        if feature_names:
            # FeatureBuilder.build 对依赖字段缺失的特征会跳过（宽容），
            # 这里同步记录 skipped，供上层感知"数据子集导致特征不可用"。
            fp = self._builder.build(sorted(feature_names))
            resolved_names = list(fp.features.keys())
            features.update(fp.features)
            requested = sorted(feature_names)
            for name in requested:
                if name not in fp.features:
                    spec = FEATURE_LIBRARY[name]
                    missing = [f for f in spec.input_fields
                               if f not in self.panel.fields]
                    skipped.append((name, missing))

        return ResolveResult(
            features=features,
            fields=field_names,
            resolved_names=resolved_names,
            skipped=skipped,
        )

    def resolve_expr(self, code: str) -> ResolveResult:
        """
        从因子表达式直接解析：抽取 AST 里所有 Name，再走 resolve。

        便捷入口，供 SandboxLayer 在只有表达式、无显式 used_fields 时调用。
        """
        import ast
        try:
            tree = ast.parse(code, mode="eval")
        except SyntaxError:
            return ResolveResult(
                features={}, fields=set(), resolved_names=[], skipped=[],
            )
        names = {
            node.id for node in ast.walk(tree)
            if isinstance(node, ast.Name)
            and node.id not in {"True", "False", "None"}
        }
        return self.resolve(names)
