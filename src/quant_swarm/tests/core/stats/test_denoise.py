"""v6.21：矩阵去噪（Marchenko-Pastur）+ 正交化 v1 负向对照测试。"""
import numpy as np
import pytest

from quant_swarm.core.stats import (
    denoise_correlation,
    denoise_covariance,
    mp_threshold,
    orthogonalize,
)


def test_mp_threshold_known_value():
    """构造已知 T/N/sigma2 → λ+ 等于解析值。"""
    # T=100, N=50, sigma2=1 → q=0.5, λ+ = (1+sqrt(0.5))^2
    expected = (1 + np.sqrt(0.5)) ** 2
    assert mp_threshold(100, 50, 1.0) == pytest.approx(expected)


def test_mp_threshold_rejects_bad_input():
    with pytest.raises(ValueError):
        mp_threshold(0, 10)
    with pytest.raises(ValueError):
        mp_threshold(10, -1)


def test_denoise_recovers_low_rank_signal():
    """低秩信号 + 高斯噪声 → 去噪后保留信号特征值、剔除噪声。"""
    rng = np.random.default_rng(11)
    T, N = 500, 20
    # 3 维信号（3 个隐藏因子）构造的低秩协方差
    F = rng.normal(0, 1, size=(T, 3))
    loadings = rng.normal(0, 1, size=(3, N))
    X = F @ loadings + rng.normal(0, 0.5, size=(T, N))  # 信号强、噪声弱

    r = denoise_covariance(X)
    # 应有 3 个显著信号特征值
    assert r.n_signal == 3
    # 去噪后仍半正定（特征值非负）
    cleaned = np.array(r.cleaned_matrix)
    evals = np.linalg.eigvalsh(cleaned)
    assert np.all(evals >= -1e-8)


def test_denoise_covariance_is_psd():
    """任意输入 → 去噪协方差仍对称半正定。"""
    rng = np.random.default_rng(3)
    X = rng.normal(0, 1, size=(200, 10))
    r = denoise_covariance(X)
    cleaned = np.array(r.cleaned_matrix)
    assert np.allclose(cleaned, cleaned.T)  # 对称
    evals = np.linalg.eigvalsh(cleaned)
    assert np.all(evals >= -1e-8)  # 半正定


def test_denoise_correlation_diagonal_is_one():
    """去噪相关系数矩阵对角还原为 1。"""
    rng = np.random.default_rng(13)
    X = rng.normal(0, 1, size=(300, 15))
    r = denoise_correlation(X, detone=True)
    cleaned = np.array(r.cleaned_matrix)
    assert np.allclose(np.diag(cleaned), 1.0, atol=1e-6)


def test_denoise_correlation_detone_flag_recorded():
    rng = np.random.default_rng(2)
    X = rng.normal(0, 1, size=(300, 15))
    r = denoise_correlation(X, detone=True)
    assert r.note == "detoned"
    r2 = denoise_correlation(X, detone=False)
    assert r2.note == ""


def test_orthogonalize_zeroes_net_exposure():
    """正交化后，权重对其它资产的净暴露归零（A @ w_orth = 0）。"""
    rng = np.random.default_rng(17)
    N = 6
    cov = np.cov(rng.normal(0, 1, size=(200, N)), rowvar=False)
    w = rng.normal(0, 1, size=N)
    w_orth = orthogonalize(w, cov)

    # 非对角暴露矩阵 A = cov - diag(diag(cov))，正交化后 A @ w_orth = 0
    A = cov - np.diag(np.diag(cov))
    net = A @ w_orth
    assert np.allclose(net, 0.0, atol=1e-8)


def test_orthogonalize_shape_mismatch_raises():
    w = np.ones(3)
    cov = np.eye(4)
    with pytest.raises(ValueError):
        orthogonalize(w, cov)


def test_denoise_rejects_bad_matrix():
    with pytest.raises(ValueError):
        denoise_covariance(np.ones((2, 5)))  # T < 3
    with pytest.raises(ValueError):
        denoise_covariance(np.ones(10))  # 1D
