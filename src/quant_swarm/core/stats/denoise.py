"""
矩阵去噪（Denoising，v6.21 新增）。

López de Prado《Advances in Financial Machine Learning》第 2 章的
Marchenko-Pastur（RMT，随机矩阵理论）去噪 + 最优正交化。

动机：
- 金融收益协方差矩阵的样本估计被大量"噪声"污染：当 T（观测数）与
  N（资产/因子数）同量级时，样本特征值分布偏离真实谱。
- Marchenko-Pastur 定理给出纯噪声矩阵的特征值谱上界 λ+：
  λ+ = σ² (1 + sqrt(N/T))²
  只有超过 λ+ 的特征值才是"信号"，其余是噪声。

能力：
1. denoise_covariance：协方差矩阵去噪（按 MP 阈值截断，噪声特征值
   收缩到其均值，保证结果仍为半正定）。
2. denoise_correlation：相关系数矩阵去噪（可选 detoning：先剥离市场
   主导的第一主成分，再去噪，最后还原对角为 1）。
3. mp_threshold：独立计算 MP 阈值（可测）。
4. orthogonalize：基于去噪协方差的最优正交化（v1 简化版：净暴露归零）。

设计约束：纯 numpy，零新增依赖。特征分解用 np.linalg.eigh（对称）。
"""
from typing import Optional

import numpy as np

from quant_swarm.core.stats.result import DenoiseResult


def mp_threshold(T: int, N: int, sigma2: float = 1.0) -> float:
    """
    Marchenko-Pastur 噪声特征值谱上界。

    λ+ = σ² (1 + sqrt(N/T))²
    T：观测数（时间步），N：变量数（资产/因子），sigma2：噪声方差。
    """
    if T <= 0 or N <= 0:
        raise ValueError(f"T={T}, N={N} 必须为正")
    q = N / T
    return float(sigma2 * (1 + np.sqrt(q)) ** 2)


def _validate_x(X: np.ndarray) -> np.ndarray:
    X = np.asarray(X, dtype=float)
    if X.ndim != 2:
        raise ValueError(f"X 必须为 2D (T × N)，得到 shape={X.shape}")
    if X.shape[0] < 3 or X.shape[1] < 2:
        raise ValueError(f"X 需要 T>=3 且 N>=2，得到 shape={X.shape}")
    return X


def denoise_covariance(X: np.ndarray,
                       sigma2: Optional[float] = None) -> DenoiseResult:
    """
    协方差矩阵去噪（Marchenko-Pastur）。

    X：收益矩阵，shape (T, N)。
    sigma2：噪声方差（None 时用迹归一化估计：sigma2 = trace(C) / N）。
    """
    X = _validate_x(X)
    T, N = X.shape

    # 样本协方差（去均值）
    Xc = X - X.mean(axis=0, keepdims=True)
    C = Xc.T @ Xc / (T - 1)

    if sigma2 is None:
        sigma2 = float(np.trace(C) / N)

    eigvals, eigvecs = np.linalg.eigh(C)
    # eigh 返回升序，翻转为降序便于处理
    eigvals = eigvals[::-1]
    eigvecs = eigvecs[:, ::-1]

    threshold = mp_threshold(T, N, sigma2)

    # 信号 = 特征值 > 阈值；噪声 = 其余
    is_signal = eigvals > threshold
    n_signal = int(np.sum(is_signal))

    # 噪声特征值收缩到其均值（保留迹，保证半正定且能量守恒）
    denoised_evals = eigvals.copy()
    if n_signal < N:
        noise_evals = eigvals[~is_signal]
        noise_mean = float(np.mean(noise_evals)) if noise_evals.size > 0 else 0.0
        denoised_evals[~is_signal] = noise_mean
    else:
        # 全部为信号：仍把阈值以下的微小特征值（若有）收缩，但此处无噪声
        # 保证 denoised_evals 非负
        denoised_evals = np.clip(denoised_evals, 0.0, None)

    # 重构：C_denoised = V diag(λ_denoised) Vᵀ
    cleaned = (eigvecs * denoised_evals) @ eigvecs.T

    return DenoiseResult(
        cleaned_matrix=cleaned.tolist(),
        eigenvalues=[float(x) for x in eigvals.tolist()],
        noise_threshold=float(threshold),
        n_signal=n_signal,
        n_total=N,
        signal_ratio=float(n_signal / N),
        denoised_eigenvalues=[float(x) for x in denoised_evals.tolist()],
        note="",
    )


def denoise_correlation(X: np.ndarray,
                        detone: bool = True,
                        sigma2: Optional[float] = None) -> DenoiseResult:
    """
    相关系数矩阵去噪。

    detone：是否先剥离"市场模式"（第一主成分），López de Prado 的
    detoning 步骤，用于去除全市场共同因子后再去噪。
    """
    X = _validate_x(X)
    T, N = X.shape
    Xc = X - X.mean(axis=0, keepdims=True)
    C = Xc.T @ Xc / (T - 1)

    # 相关系数矩阵
    stds = np.sqrt(np.diag(C))
    stds_safe = np.where(stds > 1e-12, stds, 1.0)
    corr = C / np.outer(stds_safe, stds_safe)

    if detone and N > 2:
        # 剥离第一主成分（市场模式）
        eigvals, eigvecs = np.linalg.eigh(corr)
        eigvals = eigvals[::-1]
        eigvecs = eigvecs[:, ::-1]
        # 只剥离最大特征值对应的分量
        lambda1 = eigvals[0]
        v1 = eigvecs[:, 0]
        corr = corr - lambda1 * np.outer(v1, v1)
        # 恢复对角（去均值后对角不再为 1）
        np.fill_diagonal(corr, 1.0)

    # 对 corr 做 MP 去噪（复用 denoise_covariance 的逻辑，但 sigma2 以 corr 为基准）
    eigvals, eigvecs = np.linalg.eigh(corr)
    eigvals = eigvals[::-1]
    eigvecs = eigvecs[:, ::-1]

    if sigma2 is None:
        sigma2 = float(np.trace(corr) / N)  # corr 迹 = N，故 sigma2 ≈ 1

    threshold = mp_threshold(T, N, sigma2)
    is_signal = eigvals > threshold
    n_signal = int(np.sum(is_signal))

    denoised_evals = eigvals.copy()
    if n_signal < N:
        noise_evals = eigvals[~is_signal]
        noise_mean = float(np.mean(noise_evals)) if noise_evals.size > 0 else 0.0
        denoised_evals[~is_signal] = noise_mean
    denoised_evals = np.clip(denoised_evals, 0.0, None)

    cleaned_corr = (eigvecs * denoised_evals) @ eigvecs.T
    # 还原相关系数对角为 1（去噪可能轻微破坏对角）
    np.fill_diagonal(cleaned_corr, 1.0)

    return DenoiseResult(
        cleaned_matrix=cleaned_corr.tolist(),
        eigenvalues=[float(x) for x in eigvals.tolist()],
        noise_threshold=float(threshold),
        n_signal=n_signal,
        n_total=N,
        signal_ratio=float(n_signal / N),
        denoised_eigenvalues=[float(x) for x in denoised_evals.tolist()],
        note="detoned" if detone else "",
    )


def orthogonalize(weights: np.ndarray,
                  cov: np.ndarray) -> np.ndarray:
    """
    最优正交化（v1 简化版）：基于协方差矩阵调整权重，使每个策略/资产
    对其它策略/资产的净暴露归零。

    López de Prado 原版是逐个策略做 Gram-Schmidt 正交化以降低策略间
    相关性；v1 实现退化为"非对角暴露归零"的一次解析投影：

    设 A = cov - diag(diag(cov)) 为非对角暴露矩阵（只含资产间协方差），
    目标是使 A @ w_orth = 0，即每个资产对其它资产的加权净暴露为零。
    用伪逆投影一步到位：w_orth = w - A^+ (A w)，
    由 A A^+ A = A 保证 A @ w_orth = 0 精确成立。

    weights：原始权重向量，shape (N,)。
    cov：协方差矩阵（建议传入 denoise_covariance 的去噪结果），shape (N, N)。
    """
    weights = np.asarray(weights, dtype=float)
    cov = np.asarray(cov, dtype=float)
    if weights.ndim != 1:
        raise ValueError(f"weights 必须为 1D，得到 shape={weights.shape}")
    N = weights.shape[0]
    if cov.shape != (N, N):
        raise ValueError(f"cov shape={cov.shape} 与 weights 长度 {N} 不匹配")

    # 非对角暴露矩阵 A = cov - diag(diag(cov))
    diag = np.diag(cov)
    A = cov - np.diag(diag)

    # 伪逆投影，使 A @ w_orth = 0 精确成立
    A_pinv = np.linalg.pinv(A)
    w_orth = weights - A_pinv @ (A @ weights)
    return w_orth
