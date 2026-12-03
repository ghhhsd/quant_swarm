"""合成数据测试。"""
import numpy as np
import pytest

from quant_swarm.core.data import (
    SyntheticDataGenerator, SyntheticDataConfig,
    SignalConfig, RegimeConfig, generate_synthetic_data,
)


def test_basic_generation():
    df = generate_synthetic_data(300, 50, seed=42)
    assert df.height == 300 * 50
    assert set(df.columns) == {
        "date", "asset", "returns", "close", "volume",
        "turnover", "pe_ratio", "market_cap",
    }
    assert df["asset"].n_unique() == 50


def test_reproducibility():
    df1 = generate_synthetic_data(100, 20, seed=42)
    df2 = generate_synthetic_data(100, 20, seed=42)
    assert df1.equals(df2)
    df3 = generate_synthetic_data(100, 20, seed=99)
    assert not df1.equals(df3)


def test_signal_strength():
    strong = SyntheticDataGenerator(SyntheticDataConfig(
        n_days=500, n_assets=50, seed=42,
        signal=SignalConfig(momentum_coef=0.05, noise_std=0.01),
    )).generate()
    weak = SyntheticDataGenerator(SyntheticDataConfig(
        n_days=500, n_assets=50, seed=42,
        signal=SignalConfig(momentum_coef=0.001, noise_std=0.05),
    )).generate()
    assert strong["returns"].std() > weak["returns"].std()


def test_regime_config():
    config = SyntheticDataConfig(
        n_days=500, n_assets=20, seed=42,
        regime=RegimeConfig(
            bull_prob=0.6, bear_prob=0.1, sideways_prob=0.3,
        ),
    )
    df = SyntheticDataGenerator(config).generate()
    assert df.height == 500 * 20


def test_regime_prob_validation():
    with pytest.raises(ValueError):
        RegimeConfig(bull_prob=0.5, bear_prob=0.5, sideways_prob=0.5)


def test_missing_injection():
    config = SyntheticDataConfig(
        n_days=200, n_assets=20, seed=42, missing_rate=0.1,
    )
    df = SyntheticDataGenerator(config).generate()
    assert df["returns"].is_nan().sum() > 0


def test_config_validation():
    with pytest.raises(ValueError):
        SyntheticDataConfig(n_days=10)