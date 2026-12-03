"""
内部持仓重叠。
"""
from dataclasses import dataclass, field
from typing import Dict, List, Optional
import numpy as np

from quant_swarm.candidate_tier.c3_plus_crowding.positions import (
    PositionMatrix, PositionExtractor,
)


@dataclass
class OverlapPair:
    """一对因子的重叠。"""
    fid_a: str
    fid_b: str
    cosine_similarity: float

    def to_dict(self):
        return {
            "fid_a": self.fid_a, "fid_b": self.fid_b,
            "cosine_similarity": self.cosine_similarity,
        }


@dataclass
class InternalOverlapReport:
    """内部持仓重叠报告。"""
    mean_overlap: float
    max_overlap: float
    max_pair: Optional[OverlapPair]
    n_factors: int
    n_pairs: int
    pairwise: List[OverlapPair] = field(default_factory=list)

    def to_dict(self):
        return {
            "mean_overlap": self.mean_overlap,
            "max_overlap": self.max_overlap,
            "max_pair": self.max_pair.to_dict() if self.max_pair else None,
            "n_factors": self.n_factors,
            "n_pairs": self.n_pairs,
            "pairwise": [p.to_dict() for p in self.pairwise],
        }


class InternalOverlapChecker:
    """内部持仓重叠检查器。"""

    def __init__(self, max_internal_overlap: float = 0.70):
        self.max_internal_overlap = max_internal_overlap

    @staticmethod
    def cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
        a_flat = a.flatten()
        b_flat = b.flatten()
        norm = np.linalg.norm(a_flat) * np.linalg.norm(b_flat)
        if norm < 1e-9:
            return 0.0
        return abs(float(np.dot(a_flat, b_flat) / norm))

    def check(self, positions: Dict[str, PositionMatrix]) -> InternalOverlapReport:
        fids = list(positions.keys())
        n = len(fids)
        if n < 2:
            return InternalOverlapReport(
                mean_overlap=0.0, max_overlap=0.0,
                max_pair=None, n_factors=n, n_pairs=0,
            )

        pairwise: List[OverlapPair] = []
        for i in range(n):
            for j in range(i + 1, n):
                sim = self.cosine_similarity(
                    positions[fids[i]].positions,
                    positions[fids[j]].positions,
                )
                pairwise.append(OverlapPair(fids[i], fids[j], sim))

        sims = [p.cosine_similarity for p in pairwise]
        max_idx = int(np.argmax(sims))
        max_pair = pairwise[max_idx]

        return InternalOverlapReport(
            mean_overlap=float(np.mean(sims)),
            max_overlap=float(np.max(sims)),
            max_pair=max_pair,
            n_factors=n,
            n_pairs=len(pairwise),
            pairwise=pairwise,
        )

    def incremental_check(self, new_fid: str,
                          new_position: PositionMatrix,
                          existing_positions: Dict[str, PositionMatrix]
                          ) -> List[OverlapPair]:
        pairs = []
        for fid, pos in existing_positions.items():
            sim = self.cosine_similarity(new_position.positions, pos.positions)
            pairs.append(OverlapPair(new_fid, fid, sim))
        return pairs

    def would_flag(self, report: InternalOverlapReport) -> bool:
        return report.mean_overlap > self.max_internal_overlap

    def would_flag_incremental(self, pairs: List[OverlapPair]) -> bool:
        if not pairs:
            return False
        max_sim = max(p.cosine_similarity for p in pairs)
        return max_sim > self.max_internal_overlap