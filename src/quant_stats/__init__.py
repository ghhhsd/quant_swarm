"""quant-stats：量化科研统计纯函数层（可独立发包）。

设计目标（v2 §7 阶段 2）：
- 本包是 ``quant_swarm.core.stats`` 的**纯函数内核**：DSR / BH-FDR /
  PBO / Marchenko-Pastur 去噪 / Newey-West / Sharpe→p 值。
- **零 quant_swarm 依赖**：只依赖 numpy + scipy + 标准库，可脱离主项目
  单独 import、单独测试、单独打包发行。
- ``quant_swarm.core.stats.<mod>`` 是转发到本包的薄 shim，保证既有
  ``from quant_swarm.core.stats import X`` 调用零改动。

独立性不变量（由 tests 断言防漂移）：
    本包任一模块不得 import quant_swarm.*；一旦出现反向依赖，独立发包
    即失效，独立性测试必须失败。
"""

__version__ = "0.1.0"

# 结果数据结构
from quant_stats.result import (
    DSRResult, FDRResult, TrialRecord, PBOResult, DenoiseResult,
)
# 多重检验与显著性
from quant_stats.deflated_sharpe import (
    deflated_sharpe, expected_max_sharpe, EULER_GAMMA,
)
from quant_stats.pvalue import (
    sharpe_to_pvalue, sharpes_to_pvalues, validate_pvalues,
)
from quant_stats.bh_fdr import bh_fdr, bh_fdr_from_records
from quant_stats.newey_west import newey_west_t_test, NeweyWestResult
# 过拟合与矩阵去噪
from quant_stats.pbo import compute_pbo
from quant_stats.denoise import (
    denoise_covariance, denoise_correlation, mp_threshold, orthogonalize,
)

__all__ = [
    "__version__",
    "DSRResult", "FDRResult", "TrialRecord", "PBOResult", "DenoiseResult",
    "deflated_sharpe", "expected_max_sharpe", "EULER_GAMMA",
    "sharpe_to_pvalue", "sharpes_to_pvalues", "validate_pvalues",
    "bh_fdr", "bh_fdr_from_records",
    "newey_west_t_test", "NeweyWestResult",
    "compute_pbo",
    "denoise_covariance", "denoise_correlation", "mp_threshold",
    "orthogonalize",
]
