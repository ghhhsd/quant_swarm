"""
Benjamini-Hochberg FDR（v3.1 修正①：批次内 FDR）。

关键设计：
1. FDR 是"批次内"的多重检验校正，不是"全局"。
2. 输入：同批次的 p 值列表（来自 TrialRecord）。
3. 输出：每个 p 值是否通过 FDR 校正。
4. 校验：p 值在 [0, 1]，批次内至少有 2 个试验。
"""
from typing import List
from quant_swarm.core.stats.result import FDRResult
from quant_swarm.core.stats.pvalue import validate_pvalues


def bh_fdr(p_values: List[float],
           alpha: float = 0.10,
           batch_id: str = "unknown") -> FDRResult:
    """
    BH-FDR 校正（批次内）。
    """
    if not (0 < alpha < 1):
        raise ValueError(f"alpha 必须在 (0,1)，实际 {alpha}")
    validate_pvalues(p_values)
    m = len(p_values)
    if m < 2:
        return FDRResult(
            p_values=p_values,
            flags=[p <= alpha for p in p_values],
            alpha=alpha,
            n_tests=m,
            n_significant=sum(1 for p in p_values if p <= alpha),
            batch_id=batch_id,
        )

    indexed = sorted(enumerate(p_values), key=lambda x: x[1])

    thresh_rank = 0
    for rank, (_, p) in enumerate(indexed, start=1):
        if p <= rank / m * alpha:
            thresh_rank = rank

    flags = [False] * m
    for rank, (idx, _) in enumerate(indexed, start=1):
        if rank <= thresh_rank:
            flags[idx] = True

    return FDRResult(
        p_values=p_values,
        flags=flags,
        alpha=alpha,
        n_tests=m,
        n_significant=sum(flags),
        batch_id=batch_id,
    )


def bh_fdr_from_records(records: List,
                        alpha: float = 0.10) -> FDRResult:
    """
    从 TrialRecord 列表做 BH-FDR。
    """
    if not records:
        raise ValueError("records 不能为空")
    batch_id = records[0].batch_id
    for r in records:
        if r.batch_id != batch_id:
            raise ValueError(
                f"records 中有不同批次: {batch_id} vs {r.batch_id}"
            )
    from quant_swarm.core.stats.pvalue import sharpe_to_pvalue
    p_values = [
        sharpe_to_pvalue(r.net_sharpe, r.n_obs) for r in records
    ]
    return bh_fdr(p_values, alpha, batch_id)