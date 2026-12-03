"""
持仓矩阵提取 + 采样降维。
"""
from dataclasses import dataclass
from typing import Dict
import numpy as np

from quant_swarm.core.backtest import FactorEvaluator, PanelData


@dataclass
class PositionMatrix:
    """因子持仓矩阵。"""
    fid: str
    positions: np.ndarray
    sample_days: int
    n_assets: int

    def normalized(self) -> np.ndarray:
        pos = self.positions.copy()
        row_sums = np.abs(pos).sum(axis=1, keepdims=True)
        row_sums = np.where(row_sums < 1e-9, 1.0, row_sums)
        return pos / row_sums

    def to_dict(self):
        return {
            "fid": self.fid,
            "sample_days": self.sample_days,
            "n_assets": self.n_assets,
            "positions_shape": list(self.positions.shape),
        }


class PositionExtractor:
    """持仓矩阵提取器。"""

    def __init__(self, panel: PanelData, sample_days: int = 63):
        self.panel = panel
        self.sample_days = sample_days
        self.evaluator = FactorEvaluator(panel)
        self._cache: Dict[str, PositionMatrix] = {}

    def extract(self, fid: str, code: str) -> PositionMatrix:
        if fid in self._cache:
            return self._cache[fid]

        fv = np.nan_to_num(self.evaluator.evaluate(code), nan=0.0)
        z = _cross_zscore(fv)
        positions = np.where(z > 1.0, 1.0, np.where(z < -1.0, -1.0, 0.0))

        if positions.shape[0] > self.sample_days:
            positions = positions[-self.sample_days:]

        pm = PositionMatrix(
            fid=fid,
            positions=positions,
            sample_days=positions.shape[0],
            n_assets=positions.shape[1],
        )
        self._cache[fid] = pm
        return pm

    def extract_batch(self, fids_codes: Dict[str, str]) -> Dict[str, PositionMatrix]:
        return {fid: self.extract(fid, code)
                for fid, code in fids_codes.items()}

    def invalidate(self, fid: str) -> None:
        self._cache.pop(fid, None)

    def size(self) -> int:
        return len(self._cache)


def _cross_zscore(x: np.ndarray) -> np.ndarray:
    m = np.nanmean(x, axis=1, keepdims=True)
    s = np.nanstd(x, axis=1, keepdims=True)
    return (x - m) / (s + 1e-9)