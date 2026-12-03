"""
因子行业中性化（v6.23 M2）。

关键设计：
1. 在因子值层面做行业中性化（而非收益层面），剔除「因子其实是在押行业」
   的假 Alpha。
2. v1 实现：行业内横截面 demean（最简单、无依赖、可解释性强）：
       factor_neutral = factor - 行业均值
   即每个资产减去它所属行业的当日截面均值。
3. 后续预留：市值/流动性中性化（OLS 残差化，market_cap 字段已有）。

为什么必须在因子值层面做：
- 若在收益层面做中性化，会破坏因子的经济含义（收益已是「结果」）。
- 行业中性化是因子研究的标准动作，用于回答「剔除行业 beta 后还有没有 alpha」。
"""
from typing import Dict, List, Optional
import numpy as np


def industry_neutralize(
    factor_values: np.ndarray,
    industry: Optional[np.ndarray] = None,
    industry_labels: Optional[List[str]] = None,
) -> np.ndarray:
    """
    行业中性化：行业内横截面 demean。

    参数：
    - factor_values: (T, A) 因子值矩阵
    - industry: (A,) 每列资产对应的行业标签（字符串数组），或 None（无行业信息
      则原样返回，不报错——由上层保证行业标签存在时再启用中性化）
    - industry_labels: 可选，行业标签列表（与 industry 对齐；仅作语义标注）

    返回：中性化后的 (T, A) 因子值矩阵。

    规则：
    - 某行业在某日只有一个资产时，demean 后为 0（无截面信息）。
    - 无行业标签（industry=None 或标签为空）的资产不参与中性化，保持原值。
    """
    factor_values = np.asarray(factor_values, dtype=float)
    if industry is None:
        return factor_values

    industry = np.asarray(industry, dtype=object)
    if industry.shape[0] != factor_values.shape[1]:
        raise ValueError(
            f"industry 长度 {industry.shape[0]} 与因子值资产数 "
            f"{factor_values.shape[1]} 不匹配"
        )

    result = factor_values.copy()
    # 找出有效行业标签的资产（非空、非 None）
    valid = np.array([
        (label is not None and str(label).strip() != "")
        for label in industry
    ], dtype=bool)
    if not valid.any():
        return result

    # 按行业分组，做行业内 demean
    unique_industries = set()
    for i in range(len(industry)):
        if valid[i]:
            unique_industries.add(str(industry[i]))

    for ind in unique_industries:
        col_idx = np.array([
            i for i in range(len(industry))
            if valid[i] and str(industry[i]) == ind
        ], dtype=int)
        if len(col_idx) <= 1:
            # 单资产行业：demean 后为 0（无截面信息），置 0 更合理
            result[:, col_idx] = 0.0
            continue
        ind_mean = np.nanmean(result[:, col_idx], axis=1, keepdims=True)
        result[:, col_idx] = result[:, col_idx] - ind_mean

    return result


def industry_neutralize_batch(
    factor_tensor: np.ndarray,
    industry: Optional[np.ndarray] = None,
) -> np.ndarray:
    """
    批量行业中性化：对 (N, T, A) 因子张量逐因子中性化。

    参数：
    - factor_tensor: (N, T, A)
    - industry: (A,) 行业标签

    返回：(N, T, A)
    """
    factor_tensor = np.asarray(factor_tensor, dtype=float)
    if industry is None:
        return factor_tensor
    out = np.stack([
        industry_neutralize(factor_tensor[i], industry)
        for i in range(factor_tensor.shape[0])
    ], axis=0)
    return out
