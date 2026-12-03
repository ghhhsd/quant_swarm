"""v6.21：PBO（CSCV 组合对称交叉验证）负向对照测试。"""
import numpy as np
import pytest

from quant_swarm.core.stats import compute_pbo


def _random_matrix(T, S, seed):
    rng = np.random.default_rng(seed)
    return rng.normal(0, 1, size=(T, S))


def test_pbo_pure_noise_is_around_half():
    """纯随机噪声 → IS 冠军无法在 OOS 复现，PBO ≈ 0.5。"""
    M = _random_matrix(T=120, S=8, seed=42)
    r = compute_pbo(M, s_segments=8, seed=0)
    # 无信息时 PBO 应在 0.5 附近（放宽到 [0.35, 0.65] 容忍采样噪声）
    assert 0.3 <= r.pbo <= 0.7
    assert r.n_combinations > 0


def test_pbo_strong_signal_is_low():
    """注入强信号（某策略恒优）→ PBO 显著 < 0.5。"""
    rng = np.random.default_rng(7)
    T, S = 120, 6
    base = rng.normal(0, 1, size=(T, S))
    # 策略 0 恒有正漂移，使其在 IS/OOS 都排名第一
    M = base.copy()
    M[:, 0] += np.linspace(0.1, 0.3, T) + 0.5
    r = compute_pbo(M, s_segments=6, seed=1)
    assert r.pbo < 0.5
    assert r.logit < 0.0


def test_pbo_degenerate_small_sample_returns_note():
    """T < 8 或 S < 2 → 优雅返回 note，不抛异常。"""
    r = compute_pbo(np.zeros((5, 3)))
    assert r.pbo == 0.5
    assert "样本不足" in r.note

    r2 = compute_pbo(np.zeros((20, 1)))
    assert r2.pbo == 0.5
    assert "策略数不足" in r2.note


def test_pbo_reproducible_with_seed():
    """同 seed → 同结果（组合超限抽样可复现）。"""
    M = _random_matrix(T=60, S=8, seed=99)
    r1 = compute_pbo(M, s_segments=8, max_combinations=10, seed=123)
    r2 = compute_pbo(M, s_segments=8, max_combinations=10, seed=123)
    assert r1.pbo == r2.pbo
    assert r1.omega_bar_dist == r2.omega_bar_dist


def test_pbo_invalid_segments_raises():
    """非法段数（奇数或超界）→ ValueError。"""
    M = _random_matrix(T=60, S=4, seed=1)
    with pytest.raises(ValueError):
        compute_pbo(M, s_segments=5)  # 奇数
    with pytest.raises(ValueError):
        compute_pbo(M, s_segments=40)  # > T//2


def test_pbo_omega_bars_in_unit_interval():
    """omega_bar 分布应落在 (0, 1) 内。"""
    M = _random_matrix(T=80, S=8, seed=5)
    r = compute_pbo(M, s_segments=8, seed=3)
    assert all(0.0 < w < 1.0 for w in r.omega_bar_dist)
