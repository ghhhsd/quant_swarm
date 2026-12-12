"""统计工具。"""
from quant_swarm.core.stats.result import (
    DSRResult, FDRResult, TrialRecord, PBOResult, DenoiseResult,
)
from quant_swarm.core.stats.trial_counter import (
    SearchBatchCounter, ScreeningLevel, TrialRecord as V2TrialRecord,
)
from quant_swarm.core.stats.post_hoc import PostHocAssessment, PostHocDetector
from quant_swarm.core.stats.deflated_sharpe import (
    deflated_sharpe, expected_max_sharpe, EULER_GAMMA,
)
from quant_swarm.core.stats.bh_fdr import bh_fdr, bh_fdr_from_records
from quant_swarm.core.stats.pvalue import (
    sharpe_to_pvalue, sharpes_to_pvalues, validate_pvalues,
)
from quant_swarm.core.stats.pbo import compute_pbo
from quant_swarm.core.stats.trial_recorder import (
    TrialRecorder, read_only_connection,
)
from quant_swarm.core.stats.denoise import (
    denoise_covariance, denoise_correlation, mp_threshold, orthogonalize,
)

__all__ = [
    "DSRResult", "FDRResult", "TrialRecord", "PBOResult", "DenoiseResult",
    "SearchBatchCounter", "ScreeningLevel", "V2TrialRecord",
    "PostHocAssessment", "PostHocDetector",
    "deflated_sharpe", "expected_max_sharpe", "EULER_GAMMA",
    "bh_fdr", "bh_fdr_from_records",
    "sharpe_to_pvalue", "sharpes_to_pvalues", "validate_pvalues",
    "compute_pbo",
    "TrialRecorder", "read_only_connection",
    "denoise_covariance", "denoise_correlation", "mp_threshold",
    "orthogonalize",
]