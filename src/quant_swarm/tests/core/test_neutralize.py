"""行业中性化测试（v6.23 M2）。"""
import numpy as np
import pytest

from quant_swarm.core.backtest import (
    industry_neutralize, industry_neutralize_batch,
)


def test_industry_neutralize_demeans_within_industry():
    """中性化后，每个行业的截面均值应为 0（跨资产）。"""
    rng = np.random.default_rng(0)
    T, A = 20, 6
    fv = rng.normal(0, 1, (T, A))
    # 资产 0-2 属行业 X，3-5 属行业 Y
    industry = np.array(["X", "X", "X", "Y", "Y", "Y"], dtype=object)

    out = industry_neutralize(fv, industry)

    # 行业 X 的均值应 ≈ 0
    x_mean = out[:, :3].mean(axis=1)
    y_mean = out[:, 3:].mean(axis=1)
    assert np.allclose(x_mean, 0.0, atol=1e-9)
    assert np.allclose(y_mean, 0.0, atol=1e-9)


def test_industry_neutralize_removes_industry_beta():
    """负向对照：纯行业 beta 信号应被中性化抹平。"""
    T, A = 20, 6
    # 构造：行业 X 全部 +10，行业 Y 全部 -10（纯行业 beta，无个股区分度）
    fv = np.zeros((T, A))
    fv[:, :3] = 10.0
    fv[:, 3:] = -10.0
    industry = np.array(["X", "X", "X", "Y", "Y", "Y"], dtype=object)

    out = industry_neutralize(fv, industry)
    # 中性化后，行业 beta 被完全剔除，因子值应全为 0
    assert np.allclose(out, 0.0, atol=1e-9)


def test_industry_neutralize_preserves_cross_sectional_rank():
    """中性化应保留行业内个股的相对排序。"""
    rng = np.random.default_rng(1)
    T, A = 30, 6
    fv = rng.normal(0, 1, (T, A))
    industry = np.array(["X", "X", "X", "Y", "Y", "Y"], dtype=object)

    out = industry_neutralize(fv, industry)
    # 行业内相对顺序不变：对每个行业，排序应与原值一致
    for ind_cols in ([0, 1, 2], [3, 4, 5]):
        for t in range(T):
            orig_rank = np.argsort(fv[t, ind_cols])
            new_rank = np.argsort(out[t, ind_cols])
            assert np.array_equal(orig_rank, new_rank)


def test_industry_neutralize_no_industry_returns_original():
    """无行业标签时，原样返回（不报错）。"""
    fv = np.arange(20).reshape(5, 4).astype(float)
    out = industry_neutralize(fv, None)
    assert np.array_equal(out, fv)


def test_industry_neutralize_single_asset_industry():
    """单资产行业：demean 后置 0。"""
    fv = np.ones((5, 3))
    industry = np.array(["A", "B", "B"], dtype=object)
    out = industry_neutralize(fv, industry)
    # 行业 A 只有 1 个资产，中性化后应为 0
    assert np.allclose(out[:, 0], 0.0)


def test_industry_neutralize_skips_empty_labels():
    """空标签资产不参与中性化，保持原值。"""
    fv = np.ones((5, 3)) * 5.0
    industry = np.array(["X", "", None], dtype=object)
    out = industry_neutralize(fv, industry)
    # 空标签资产保持原值 5.0
    assert np.allclose(out[:, 1], 5.0)
    assert np.allclose(out[:, 2], 5.0)
    # 行业 X 单资产 → 0
    assert np.allclose(out[:, 0], 0.0)


def test_industry_neutralize_batch():
    """批量中性化 (N, T, A)。"""
    rng = np.random.default_rng(2)
    N, T, A = 3, 20, 6
    tensor = rng.normal(0, 1, (N, T, A))
    industry = np.array(["X", "X", "X", "Y", "Y", "Y"], dtype=object)
    out = industry_neutralize_batch(tensor, industry)
    assert out.shape == (N, T, A)
    # 每个因子的行业均值都应为 0
    for i in range(N):
        assert np.allclose(out[i, :, :3].mean(axis=1), 0.0, atol=1e-9)
        assert np.allclose(out[i, :, 3:].mean(axis=1), 0.0, atol=1e-9)


def test_industry_neutralize_length_mismatch_raises():
    """industry 长度与资产数不匹配应抛错。"""
    fv = np.ones((5, 4))
    industry = np.array(["X", "Y"], dtype=object)
    with pytest.raises(ValueError):
        industry_neutralize(fv, industry)
