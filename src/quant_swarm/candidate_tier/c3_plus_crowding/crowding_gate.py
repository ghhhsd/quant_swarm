"""
C3+ 持仓拥挤度门（v3.8：共拥挤升为入库拒绝）。

关键变更：
1. 因子级共拥挤从"只观测"升为"入库侧拒绝理由"。
2. 对进入主干精英池的因子，共拥挤超阈值应触发拒绝或降权。
3. 市场级外部拥挤仍然只观测（不可控），但因子级共拥挤是可控的入库信号。
"""
from dataclasses import dataclass
from typing import Dict, List, Optional
import numpy as np

from quant_swarm.candidate_tier.c3_plus_crowding.positions import (
    PositionExtractor, PositionMatrix,
)
from quant_swarm.candidate_tier.c3_plus_crowding.internal_overlap import (
    InternalOverlapChecker, InternalOverlapReport, OverlapPair,
)
from quant_swarm.candidate_tier.c3_plus_crowding.external_proxy import (
    ExternalProxyExtractor, ExternalProxyReport,
)
from quant_swarm.core.backtest import PanelData
from quant_swarm.core.config import GLOBAL_THRESHOLDS
from quant_swarm.core.event_log import EventLog, GLOBAL_EVENT_LOG

from quant_swarm.core.events import CROWDING_SHADOW_DECISION, CROWDING_SHADOW_SUMMARY

@dataclass
class CrowdingDecision:
    """
    拥挤度决策（v3.8：加共拥挤拒绝）。
    """
    fid: str
    internal_overlap: InternalOverlapReport
    external_proxy: ExternalProxyReport
    flagged: bool
    reason: str
    shadow: bool = True
    # v3.8 新增：因子级共拥挤
    factor_crowding: Optional[Dict[str, float]] = None
    crowding_rejected: bool = False
    crowding_reject_reason: Optional[str] = None

    def to_dict(self):
        return {
            "fid": self.fid,
            "internal_overlap": self.internal_overlap.to_dict(),
            "external_proxy": self.external_proxy.to_dict(),
            "flagged": self.flagged,
            "reason": self.reason,
            "shadow": self.shadow,
            "factor_crowding": self.factor_crowding,
            "crowding_rejected": self.crowding_rejected,
            "crowding_reject_reason": self.crowding_reject_reason,
        }


class CrowdingGate:
    """C3+ 持仓拥挤度门（v3.8）。"""

    def __init__(self, panel: PanelData,
                 max_internal_overlap: float = 0.70,
                 sample_days: int = 63,
                 crowding_reject_threshold: Optional[float] = None,
                 event_log: Optional[EventLog] = None):
        self.panel = panel
        self.extractor = PositionExtractor(panel, sample_days=sample_days)
        self.internal_checker = InternalOverlapChecker(max_internal_overlap)
        self.external_extractor = ExternalProxyExtractor()
        self.event_log = event_log or GLOBAL_EVENT_LOG
        self._external_cache: Optional[ExternalProxyReport] = None
        # v3.8：共拥挤拒绝阈值
        self.crowding_reject_threshold = (
                crowding_reject_threshold
                or GLOBAL_THRESHOLDS.crowding_reject_threshold
        )

    def _get_external(self) -> ExternalProxyReport:
        if self._external_cache is None:
            self._external_cache = self.external_extractor.extract(self.panel)
        return self._external_cache

    def evaluate(self, fids_codes: Dict[str, str],
                 factor_returns: Optional[np.ndarray] = None,
                 other_factors_returns: Optional[np.ndarray] = None
                 ) -> CrowdingDecision:
        """评估拥挤度（含因子级共拥挤）。"""
        positions = self.extractor.extract_batch(fids_codes)
        internal = self.internal_checker.check(positions)
        external = self._get_external()
        flagged = self.internal_checker.would_flag(internal)
        reason = (f"内部重叠均值 {internal.mean_overlap:.3f} > "
                  f"{self.internal_checker.max_internal_overlap}"
                  if flagged else "ok")

        # v3.8：因子级共拥挤（若提供收益序列）
        factor_crowding = None
        crowding_rejected = False
        crowding_reject_reason = None

        if factor_returns is not None and other_factors_returns is not None:
            factor_crowding = self.external_extractor._factor_crowding_proxy(
                factor_returns, other_factors_returns,
            )
            # 判定：共拥挤超阈值 → 拒绝
            crowding_score = self._compute_crowding_score(factor_crowding)
            if crowding_score >= self.crowding_reject_threshold:
                crowding_rejected = True
                crowding_reject_reason = (
                    f"因子级共拥挤 {crowding_score:.2f} >= "
                    f"{self.crowding_reject_threshold} "
                    f"(信号: {factor_crowding})"
                )

        first_fid = next(iter(fids_codes)) if fids_codes else "group"
        decision = CrowdingDecision(
            fid=first_fid,
            internal_overlap=internal,
            external_proxy=external,
            flagged=flagged,
            reason=reason,
            shadow=True,
            factor_crowding=factor_crowding,
            crowding_rejected=crowding_rejected,
            crowding_reject_reason=crowding_reject_reason,
        )
        self.event_log.append(CROWDING_SHADOW_DECISION, decision.to_dict())
        return decision

    @staticmethod
    def _compute_crowding_score(factor_crowding: Dict[str, float]) -> float:
        """
        计算共拥挤综合分数。

        - corr_rise > 0：相关性上升，越大越拥挤
        - drawdown_cluster > 0：回撤聚集，越大越拥挤
        综合分数 = max(corr_rise, drawdown_cluster)
        """
        corr_rise = factor_crowding.get("corr_rise", 0.0)
        drawdown_cluster = factor_crowding.get("drawdown_cluster", 0.0)
        return float(max(corr_rise, drawdown_cluster))

    def evaluate_incremental(self, new_fid: str, new_code: str,
                             existing_fids_codes: Dict[str, str]
                             ) -> CrowdingDecision:
        """增量检查。"""
        new_pos = self.extractor.extract(new_fid, new_code)
        existing_positions = {
            fid: self.extractor.extract(fid, code)
            for fid, code in existing_fids_codes.items()
        }
        pairs = self.internal_checker.incremental_check(
            new_fid, new_pos, existing_positions,
        )
        sims = [p.cosine_similarity for p in pairs]
        internal = InternalOverlapReport(
            mean_overlap=float(np.mean(sims)) if sims else 0.0,
            max_overlap=float(np.max(sims)) if sims else 0.0,
            max_pair=max(pairs, key=lambda p: p.cosine_similarity) if pairs else None,
            n_factors=len(existing_positions) + 1,
            n_pairs=len(pairs),
            pairwise=pairs,
        )
        external = self._get_external()
        flagged = self.internal_checker.would_flag_incremental(pairs)
        reason = (f"新因子最大重叠 {internal.max_overlap:.3f} > "
                  f"{self.internal_checker.max_internal_overlap}"
                  if flagged else "ok")

        decision = CrowdingDecision(
            fid=new_fid,
            internal_overlap=internal,
            external_proxy=external,
            flagged=flagged,
            reason=reason,
            shadow=True,
        )
        self.event_log.append(CROWDING_SHADOW_DECISION, decision.to_dict())
        return decision

    def shadow_summary(self,
                       decisions: List[CrowdingDecision]) -> Dict:
        """shadow 汇总。"""
        n_total = len(decisions)
        n_flagged = sum(1 for d in decisions if d.flagged)
        n_crowding_rejected = sum(1 for d in decisions if d.crowding_rejected)
        summary = {
            "n_total": n_total,
            "n_flagged": n_flagged,
            "n_crowding_rejected": n_crowding_rejected,
            "flag_rate": n_flagged / n_total if n_total else 0.0,
            "crowding_reject_rate": (n_crowding_rejected / n_total
                                     if n_total else 0.0),
            "internal_overlap_mean": float(np.mean(
                [d.internal_overlap.mean_overlap for d in decisions])
            ) if decisions else 0.0,
            "external_proxy_available": all(
                d.external_proxy.n_metrics > 0 for d in decisions
            ) if decisions else False,
        }
        self.event_log.append(CROWDING_SHADOW_SUMMARY, summary)
        return summary