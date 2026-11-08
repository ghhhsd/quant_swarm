"""
统计结果数据结构。
"""
from dataclasses import dataclass, field
from typing import List, Optional, Dict


@dataclass
class DSRResult:
    """Deflated Sharpe Ratio 结果。"""
    sharpe: float
    dsr: float
    n_trials: int
    n_obs: int
    expected_max_sharpe: float
    skew: float
    kurt: float
    skew_kurt_source: str  # "empirical" / "explicit" / "normal_assumption"
    note: str = ""

    def to_dict(self):
        return {
            "sharpe": self.sharpe,
            "dsr": self.dsr,
            "n_trials": self.n_trials,
            "n_obs": self.n_obs,
            "expected_max_sharpe": self.expected_max_sharpe,
            "skew": self.skew,
            "kurt": self.kurt,
            "skew_kurt_source": self.skew_kurt_source,
            "note": self.note,
        }


@dataclass
class FDRResult:
    """BH-FDR 结果。"""
    p_values: List[float]
    flags: List[bool]
    alpha: float
    n_tests: int
    n_significant: int
    batch_id: str

    def to_dict(self):
        return {
            "p_values": self.p_values,
            "flags": self.flags,
            "alpha": self.alpha,
            "n_tests": self.n_tests,
            "n_significant": self.n_significant,
            "batch_id": self.batch_id,
        }


@dataclass
class TrialRecord:
    """单次试验记录。"""
    batch_id: str
    hid: str
    trial_index: int
    net_sharpe: float
    n_obs: int
    timestamp: float

    def to_dict(self):
        return {
            "batch_id": self.batch_id,
            "hid": self.hid,
            "trial_index": self.trial_index,
            "net_sharpe": self.net_sharpe,
            "n_obs": self.n_obs,
            "timestamp": self.timestamp,
        }