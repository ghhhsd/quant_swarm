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


@dataclass
class PBOResult:
    """Probability of Backtest Overfitting（CSCV）结果。"""
    pbo: float
    logit: float
    n_combinations: int
    n_segments: int
    omega_bar_dist: List[float]
    degradation: float
    is_oos_sd: Optional[float]
    sampled: bool = False
    note: str = ""

    def to_dict(self):
        return {
            "pbo": self.pbo,
            "logit": self.logit,
            "n_combinations": self.n_combinations,
            "n_segments": self.n_segments,
            "omega_bar_dist": self.omega_bar_dist,
            "degradation": self.degradation,
            "is_oos_sd": self.is_oos_sd,
            "sampled": self.sampled,
            "note": self.note,
        }


@dataclass
class DenoiseResult:
    """矩阵去噪结果。"""
    cleaned_matrix: List[List[float]]
    eigenvalues: List[float]
    noise_threshold: float
    n_signal: int
    n_total: int
    signal_ratio: float
    denoised_eigenvalues: List[float]
    note: str = ""

    def to_dict(self):
        return {
            "cleaned_matrix": self.cleaned_matrix,
            "eigenvalues": self.eigenvalues,
            "noise_threshold": self.noise_threshold,
            "n_signal": self.n_signal,
            "n_total": self.n_total,
            "signal_ratio": self.signal_ratio,
            "denoised_eigenvalues": self.denoised_eigenvalues,
            "note": self.note,
        }