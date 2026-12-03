"""
Probability of Backtest Overfitting（PBO，v6.21 新增）。

López de Prado《Advances in Financial Machine Learning》第 11 章的 CSCV
（Combinatorially Symmetric Cross-Validation，组合对称交叉验证）。

动机：
- DSR 校正的是"Sharpe 多重检验后的真实性"，但无法回答"样本内冠军在
  样本外会掉队多少"。
- PBO 直接度量：样本内(IS)排名第一的策略，在样本外(OOS)相对排名掉出
  前一半的概率。PBO 越接近 1，说明过拟合越严重。

算法（CSCV）：
1. 收益矩阵 M：shape (T, S)，T 个时间步 × S 个策略/配置。
2. 把 T 切成 S 段（要求 S 为偶数），构成 S × S 的组合矩阵。
3. 每次取 S/2 段作 IS，其余 S/2 段作 OOS，遍历 C(S, S/2) 个对称组合。
4. 对每个组合：IS 内按绩效排名，取 IS 冠军（即相对排名 1.0），
   记其在 OOS 中的相对排名 omega_bar = rank_oos / (n_oos + 1)。
5. PBO = 频数(omega_bar < 0.5) / 组合总数。
6. 附加输出：logit（对数几率）、omega_bar 分布、绩效退化
   （IS 冠军 OOS Sharpe 相对 IS 的衰减）、IS 与 OOS 的一阶随机占优。

设计约束：
- 纯 numpy / scipy，零新增依赖。
- seed 可注入，保证可复现（组合数超限时抽样需要随机）。
- 段数 S 默认取能整除 T 的最大偶数（>= 4，<= T // 2 的合理上界）。
"""
from dataclasses import dataclass
from typing import List, Optional, Tuple

import numpy as np
from scipy import stats as scipy_stats

from quant_swarm.core.stats.result import PBOResult


# 组合数上限：C(S, S/2) 超过该值时随机抽样，防止组合爆炸
DEFAULT_MAX_COMBINATIONS = 1000

# 段数上界（避免 S 过大导致每段观测过少）
DEFAULT_MAX_SEGMENTS = 16


@dataclass
class _PBOParams:
    """内部：解析后的 CSCV 参数。"""
    s_segments: int
    n_combinations: int
    sampled: bool


def _parse_segments(T: int, s_segments: Optional[int]) -> int:
    """
    解析段数 S。

    - 未指定：取能整除 T 的最大偶数，>= 4 且 <= min(DEFAULT_MAX_SEGMENTS, T // 2)。
    - 显式指定：必须是偶数且 2 <= S <= T // 2（保证每段 >= 2 个观测）。
    """
    if s_segments is None:
        # 候选偶数：从 min(DEFAULT_MAX_SEGMENTS, T // 2) 往下找第一个能整除 T 的偶数
        upper = min(DEFAULT_MAX_SEGMENTS, T // 2)
        if upper < 4:
            upper = T // 2
        s = upper
        while s >= 4:
            if s % 2 == 0 and T % s == 0:
                return s
            s -= 1
        # 找不到能整除的偶数，退回不整除的最大偶数（尾部弃观测）
        s = upper if upper % 2 == 0 else upper - 1
        return max(s, 2)
    else:
        if s_segments < 2 or s_segments > T // 2:
            raise ValueError(
                f"s_segments={s_segments} 必须满足 2 <= s_segments <= T//2 ({T // 2})"
            )
        if s_segments % 2 != 0:
            raise ValueError(f"s_segments 必须为偶数，得到 {s_segments}")
        return s_segments


def _n_combinations(S: int) -> int:
    """C(S, S/2) 的组合数（对称组合总数）。"""
    from math import comb
    return comb(S, S // 2)


def _sharpe(col: np.ndarray) -> float:
    """列向 Sharpe（年化与否不影响排名，故用简单 Sharpe）。"""
    col = np.asarray(col, dtype=float)
    if col.size < 2:
        return 0.0
    std = col.std(ddof=1)
    if std <= 1e-12:
        return 0.0
    return float(col.mean() / std)


def _performance(split: np.ndarray) -> float:
    """子矩阵绩效：对各策略算 Sharpe 后取均值（CSCV 的默认绩效度量）。"""
    if split.shape[1] == 0:
        return 0.0
    sharpes = [_sharpe(split[:, j]) for j in range(split.shape[1])]
    return float(np.mean(sharpes))


def _relative_rank_of_is_winner(is_split: np.ndarray,
                                oos_split: np.ndarray) -> float:
    """
    返回 IS 冠军在 OOS 中的相对排名 omega_bar（归一化到 (0, 1)）。

    冠军 = IS 中 Sharpe 最高的策略列；若并列取第一个。
    omega_bar = rank_oos / (n_oos_strategies + 1)，使不同 OOS 规模可比。
    """
    n_oos = oos_split.shape[1]
    if n_oos == 0:
        return 0.5  # 退化：无 OOS 列，取中性值
    is_sharpes = np.array([_sharpe(is_split[:, j]) for j in range(is_split.shape[1])])
    winner_idx = int(np.argmax(is_sharpes))
    winner_series = oos_split[:, winner_idx]
    winner_sharpe = _sharpe(winner_series)

    oos_sharpes = np.array([_sharpe(oos_split[:, j]) for j in range(n_oos)])
    # 升序排名（1 = 最差），冠军 Sharpe 在 OOS 中的排名
    rank_oos = int(np.sum(oos_sharpes < winner_sharpe)) + 1
    return rank_oos / (n_oos + 1)


def compute_pbo(matrix: np.ndarray,
                s_segments: Optional[int] = None,
                max_combinations: int = DEFAULT_MAX_COMBINATIONS,
                seed: Optional[int] = None) -> PBOResult:
    """
    Probability of Backtest Overfitting。

    matrix：策略收益矩阵，shape (T, S)。T 为时间步，S 为策略/配置数。
    s_segments：时间切片段数（偶数）。None 时自动解析。
    max_combinations：组合数上限，超限时随机抽样。
    seed：抽样随机种子（可复现）。
    """
    matrix = np.asarray(matrix, dtype=float)
    if matrix.ndim != 2:
        raise ValueError(f"matrix 必须为 2D，得到 shape={matrix.shape}")
    T, S = matrix.shape
    if T < 8:
        return PBOResult(
            pbo=0.5, logit=0.0, n_combinations=0, n_segments=0,
            omega_bar_dist=[], degradation=0.0, is_oos_sd=None,
            note=f"T={T} < 8，样本不足，无法做 CSCV",
        )
    if S < 2:
        return PBOResult(
            pbo=0.5, logit=0.0, n_combinations=0, n_segments=0,
            omega_bar_dist=[], degradation=0.0, is_oos_sd=None,
            note=f"S={S} < 2，策略数不足，无法排名",
        )

    # 段数解析（可能抛 ValueError）
    n_seg = _parse_segments(T, s_segments)

    # 把 T 切成 n_seg 段（尾部无法整除的观测丢弃）
    seg_len = T // n_seg
    usable_T = seg_len * n_seg
    segs = [matrix[i * seg_len:(i + 1) * seg_len, :] for i in range(n_seg)]

    # 对称组合索引：从 n_seg 段中选 n_seg//2 段作 IS，其余作 OOS
    half = n_seg // 2
    total_comb = _n_combinations(n_seg)

    rng = np.random.default_rng(seed)
    if total_comb <= max_combinations:
        # 全组合（组合对称：每个组合与其补集对称出现，故遍历一半即可，
        # 这里遍历所有 IS 子集，补集对称性天然由遍历覆盖）
        combos = _all_combinations(n_seg, half)
        sampled = False
    else:
        combos = _sample_combinations(n_seg, half, max_combinations, rng)
        sampled = True

    omega_bars: List[float] = []
    is_sharpes_all: List[float] = []
    oos_sharpes_all: List[float] = []

    for is_idx in combos:
        is_set = set(is_idx)
        oos_idx = [i for i in range(n_seg) if i not in is_set]
        if not oos_idx:
            continue
        is_block = np.vstack([segs[i] for i in sorted(is_idx)])
        oos_block = np.vstack([segs[i] for i in sorted(oos_idx)])
        omega = _relative_rank_of_is_winner(is_block, oos_block)
        omega_bars.append(omega)

        # 绩效退化：IS 冠军在 OOS 的 Sharpe vs IS 的 Sharpe
        is_champ_sharpe = max(_sharpe(is_block[:, j]) for j in range(is_block.shape[1]))
        oos_champ_sharpe = _sharpe(oos_block[:, np.argmax(
            [_sharpe(is_block[:, j]) for j in range(is_block.shape[1])])])
        is_sharpes_all.append(is_champ_sharpe)
        oos_sharpes_all.append(oos_champ_sharpe)

    n_used = len(omega_bars)
    if n_used == 0:
        return PBOResult(
            pbo=0.5, logit=0.0, n_combinations=0, n_segments=n_seg,
            omega_bar_dist=[], degradation=0.0, is_oos_sd=None,
            note="无有效组合",
        )

    omega_arr = np.array(omega_bars)
    pbo = float(np.mean(omega_arr < 0.5))

    # logit：log(PBO / (1 - PBO))，clip 防 inf
    p_clip = float(np.clip(pbo, 1e-9, 1 - 1e-9))
    logit = float(np.log(p_clip / (1 - p_clip)))

    # 绩效退化：IS 冠军 OOS Sharpe 相对 IS 的平均衰减率
    is_arr = np.array(is_sharpes_all)
    oos_arr = np.array(oos_sharpes_all)
    denom = np.abs(is_arr)
    denom_safe = np.where(denom > 1e-12, denom, 1.0)
    degradation = float(np.mean((is_arr - oos_arr) / denom_safe))

    # 一阶随机占优：IS 与 OOS Sharpe 分布比较（P(X_IS >= x) vs P(X_OOS >= x)）
    is_oos_sd = _first_order_sd(is_arr, oos_arr)

    return PBOResult(
        pbo=pbo,
        logit=logit,
        n_combinations=n_used,
        n_segments=n_seg,
        omega_bar_dist=[float(x) for x in omega_arr.tolist()],
        degradation=degradation,
        is_oos_sd=is_oos_sd,
        sampled=sampled,
        note="组合数超限已抽样" if sampled else "",
    )


def _all_combinations(n: int, k: int) -> List[Tuple[int, ...]]:
    """生成所有 C(n, k) 组合（整数索引）。"""
    from itertools import combinations
    return list(combinations(range(n), k))


def _sample_combinations(n: int, k: int, limit: int,
                         rng: np.random.Generator) -> List[Tuple[int, ...]]:
    """随机抽样 limit 个组合（无放回，保证不重复）。"""
    from itertools import combinations
    all_c = list(combinations(range(n), k))
    total = len(all_c)
    if total <= limit:
        return all_c
    idx = rng.choice(total, size=limit, replace=False)
    idx = np.sort(idx)
    return [all_c[int(i)] for i in idx]


def _first_order_sd(a: np.ndarray, b: np.ndarray) -> Optional[float]:
    """
    一阶随机占优检验：a 是否一阶随机占优 b。

    用 KS 检验 a > b 的单侧统计量（a 的分布整体更大）。
    返回 KS 统计量（非 p 值），便于结果解释。
    """
    if a.size == 0 or b.size == 0:
        return None
    ks = scipy_stats.ks_2samp(a, b, alternative="greater")
    return float(ks.statistic)
