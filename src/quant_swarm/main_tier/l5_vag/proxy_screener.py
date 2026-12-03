"""
代理打分级联（v4.2：分阶段升档）。

关键设计：
1. 代理打分不是"一层"，是"随样本量分阶段升档的级联"。
2. 冷启动期（样本不足）：只做 C1.5 语义+AST 双去重 + 子样本单因子 IC。
3. 样本攒够：才训练"族×regime→alpha"分类器，加进级联。
4. 每一层筛掉的叙事都计入 N（被统计结果筛过）。

为什么需要：
- 把最贵的 L2（5 次 LLM 调用）放在漏斗最前面，是成本爆炸的根因。
- 代理打分不是"免费"，它需要（a）子样本回测的工程成本，
  或（b）小分类器的训练数据冷启动成本。
- 分阶段升档同时化解"冷启动死结"和"不破 shadow 纪律"。
"""
from dataclasses import dataclass
from enum import Enum
from typing import Dict, List, Optional, Callable
import numpy as np

from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import PROXY_CLASSIFIER_TRAINED, STAGE_UPGRADED

class CascadeStage(str, Enum):
    """级联阶段。"""
    COLD_START = "cold_start"        # 冷启动：去重 + 子样本 IC
    WARM = "warm"                    # 样本攒够：加分类器
    MATURE = "mature"                # 成熟：分类器 + 更细粒度


@dataclass
class ProxyScore:
    """代理打分结果。"""
    hid: str
    stage: str
    passed: bool
    dedup_distance: float
    subsample_ic: Optional[float]
    classifier_score: Optional[float]
    reason: str


class ProxyScreener:
    """
    代理打分级联。

    用法：
        screener = ProxyScreener()
        result = screener.screen(
            narratives=[...],
            known_codes=[...],
            stage=CascadeStage.COLD_START,
        )
    """

    def __init__(self,
                 dedup_threshold: float = 0.3,
                 min_subsample_ic: float = 0.01,
                 classifier_threshold: float = 0.6,
                 min_samples_for_classifier: int = 500,
                 event_log: Optional[EventLog] = None):
        self.dedup_threshold = dedup_threshold
        self.min_subsample_ic = min_subsample_ic
        self.classifier_threshold = classifier_threshold
        self.min_samples_for_classifier = min_samples_for_classifier
        self.event_log = event_log or GLOBAL_EVENT_LOG
        # 分类器（冷启动期不存在）
        self._classifier = None
        self._n_samples_seen = 0

    def detect_stage(self) -> CascadeStage:
        """检测当前阶段（阈值取自冻结表，不允许 Agent 临场决定）。"""
        from quant_swarm.core.config import FROZEN_CASCADE_TIERS, cascade_tiers_hash
        frozen_min = FROZEN_CASCADE_TIERS["cold_start"][
            "min_samples_for_classifier"]
        if self._classifier is not None:
            new_stage = CascadeStage.MATURE
        elif self._n_samples_seen >= frozen_min:
            new_stage = CascadeStage.WARM
        else:
            new_stage = CascadeStage.COLD_START

        old_stage = getattr(self, "_last_stage", None)
        if new_stage.value != old_stage:
            self._last_stage = new_stage.value
            self.event_log.append(STAGE_UPGRADED, {
                "from": old_stage,
                "to": new_stage.value,
                "tiers_hash": cascade_tiers_hash(),
                "n_samples_seen": self._n_samples_seen,
            })
        return new_stage

    def screen(self, hid: str, code: str,
               known_codes: List[str],
               subsample_ic_fn: Optional[Callable[[str], float]] = None,
               family: str = "other",
               regime: str = "sideways") -> ProxyScore:
        """
        对单个叙事做代理打分。

        三个阶段：
        - COLD_START：去重 + 子样本 IC
        - WARM：去重 + 子样本 IC + 分类器（若已训练）
        - MATURE：同 WARM
        """
        stage = self.detect_stage()

        # 1) 去重（所有阶段都有）
        dedup_distance = self._dedup_distance(code, known_codes)
        if dedup_distance < self.dedup_threshold:
            return ProxyScore(
                hid=hid, stage=stage.value, passed=False,
                dedup_distance=dedup_distance,
                subsample_ic=None, classifier_score=None,
                reason=f"去重命中（距离 {dedup_distance:.2f} < {self.dedup_threshold}）",
            )

        # 2) 子样本 IC（所有阶段都有）
        subsample_ic = None
        if subsample_ic_fn is not None:
            subsample_ic = subsample_ic_fn(code)
            if abs(subsample_ic) < self.min_subsample_ic:
                return ProxyScore(
                    hid=hid, stage=stage.value, passed=False,
                    dedup_distance=dedup_distance,
                    subsample_ic=subsample_ic, classifier_score=None,
                    reason=f"子样本 IC {subsample_ic:.4f} < {self.min_subsample_ic}",
                )

        # 3) 分类器（WARM / MATURE 阶段）
        classifier_score = None
        if stage in (CascadeStage.WARM, CascadeStage.MATURE) and self._classifier is not None:
            classifier_score = self._classifier.predict(family, regime)
            if classifier_score < self.classifier_threshold:
                return ProxyScore(
                    hid=hid, stage=stage.value, passed=False,
                    dedup_distance=dedup_distance,
                    subsample_ic=subsample_ic,
                    classifier_score=classifier_score,
                    reason=f"分类器分数 {classifier_score:.2f} < {self.classifier_threshold}",
                )

        # 通过
        self._n_samples_seen += 1
        return ProxyScore(
            hid=hid, stage=stage.value, passed=True,
            dedup_distance=dedup_distance,
            subsample_ic=subsample_ic,
            classifier_score=classifier_score,
            reason="ok",
        )

    @staticmethod
    def _dedup_distance(code: str, known_codes: List[str]) -> float:
        """去重距离（token Jaccard）。"""
        import re
        if not known_codes:
            return 1.0
        ta = set(re.findall(r"[a-zA-Z_]+|\d+", code))
        min_dist = 1.0
        for kc in known_codes:
            tb = set(re.findall(r"[a-zA-Z_]+|\d+", kc))
            if not ta or not tb:
                continue
            dist = 1.0 - len(ta & tb) / len(ta | tb)
            min_dist = min(min_dist, dist)
        return min_dist

    def train_classifier(self, samples: List[Dict]):
        """
        训练分类器（样本攒够后调用）。

        samples：[{"family": ..., "regime": ..., "alpha": bool}]
        """
        if len(samples) < self.min_samples_for_classifier:
            raise ValueError(
                f"样本数 {len(samples)} < {self.min_samples_for_classifier}")
        # 简化：用统计频率作为分类器（真实实现用 LightGBM）
        from collections import defaultdict
        counts = defaultdict(lambda: {"pos": 0, "total": 0})
        for s in samples:
            key = (s["family"], s["regime"])
            counts[key]["total"] += 1
            if s["alpha"]:
                counts[key]["pos"] += 1

        class FrequencyClassifier:
            def predict(self, family: str, regime: str) -> float:
                key = (family, regime)
                c = counts.get(key)
                if c is None or c["total"] == 0:
                    return 0.5
                return c["pos"] / c["total"]

        self._classifier = FrequencyClassifier()
        self.event_log.append(PROXY_CLASSIFIER_TRAINED, {
            "n_samples": len(samples),
            "n_categories": len(counts),
        })