"""v5.6 FeatureBuilder 接入 L1 因子生成测试。"""
import pytest
import numpy as np

from quant_swarm.core.data import generate_synthetic_data, DATA_CONTRACT
from quant_swarm.core.backtest import PanelBuilder
from quant_swarm.core.features import (
    FEATURE_LIBRARY, FEATURE_NAMES, FeatureResolver, FEATURE_DTYPES,
    is_feature, split_fields_and_features,
)
from quant_swarm.core.dsl import DSLChecker
from quant_swarm.core.executor import RestrictedEnv
from quant_swarm.main_tier.l1_favor.facts import FactChecker
from quant_swarm.main_tier.l1_favor.narrative import Narrative, Direction, DecayPattern
from quant_swarm.main_tier.l4_sandbox import SandboxLayer


def _make_panel():
    df = generate_synthetic_data(300, 20, seed=42)
    return PanelBuilder().build(df)


def _make_narrative():
    return Narrative(
        hid="h_test",
        mechanism_family="momentum",
        direction=Direction.LONG,
        conditions=[],
        decay=DecayPattern.UNKNOWN,
        economic_logic="趋势延续",
        falsifiable_statement="动量因子正向下期收益",
    )


# --- FeatureResolver ---

def test_feature_resolver_splits_fields_and_features():
    resolver = FeatureResolver(_make_panel())
    result = resolver.resolve({"skewness_20", "returns", "ema_20"})
    assert set(result.resolved_names) == {"skewness_20", "ema_20"}
    assert result.fields == {"returns"}


def test_feature_resolver_builds_arrays():
    resolver = FeatureResolver(_make_panel())
    result = resolver.resolve({"skewness_20"})
    assert result.features["skewness_20"].shape == (300, 20)


def test_feature_resolver_skips_missing_dependency():
    # 合成数据没有 northbound_net_flow，依赖它的特征应被跳过并记录。
    resolver = FeatureResolver(_make_panel())
    result = resolver.resolve({"northbound_flow_intensity"})
    assert "northbound_flow_intensity" not in result.features
    assert result.skipped, "依赖字段缺失的特征应记录在 skipped"


def test_split_fields_and_features():
    fields, feats = split_fields_and_features(
        {"returns", "skewness_20", "close", "madeup"}
    )
    assert fields == {"returns", "close", "madeup"}
    assert feats == {"skewness_20"}


def test_feature_dtypes_all_float64():
    for name in FEATURE_NAMES:
        assert FEATURE_DTYPES[name] == "float64"
    assert is_feature("skewness_20")
    assert not is_feature("returns")


# --- DSLChecker 白名单纳入特征名 ---

def test_dsl_checker_accepts_feature_name():
    checker = DSLChecker()
    result = checker.check("skewness_20 - ema_20")
    assert result.ok, f"特征名表达式应通过: {result.stage}: {result.reason}"
    assert result.inferred_type == "float64"


def test_dsl_checker_rejects_unknown_name():
    checker = DSLChecker()
    result = checker.check("madeup_feature - ema_20")
    assert not result.ok
    assert result.stage == "ast"


def test_dsl_checker_mixed_field_and_feature():
    checker = DSLChecker()
    result = checker.check("skewness_20 / ts_mean(close, 20)")
    assert result.ok


# --- RestrictedEnv 注入特征 ---

def test_restricted_env_injects_features():
    panel = _make_panel()
    resolver = FeatureResolver(panel)
    resolved = resolver.resolve_expr("skewness_20 - ema_20")
    env = RestrictedEnv(panel.fields, features=resolved.features)
    g = env.build_globals()
    assert "skewness_20" in g
    assert "ema_20" in g
    result = eval("skewness_20 - ema_20", {"__builtins__": {}}, g)
    assert np.asarray(result).shape == (300, 20)
    assert "skewness_20" in env.fingerprint()["feature_names"]


def test_restricted_env_without_features_backward_compat():
    panel = _make_panel()
    env = RestrictedEnv(panel.fields)
    g = env.build_globals()
    assert "returns" in g
    assert "skewness_20" not in g
    assert env.fingerprint()["feature_names"] == []


# --- SandboxLayer 接入 FeatureResolver ---

def test_sandbox_check_accepts_feature_expr():
    # SandboxLayer.check 走 DSLChecker，特征名表达式应通过（不触发子进程）。
    sandbox = SandboxLayer()
    result = sandbox.check("skewness_20 - ema_20")
    assert result.ok
    assert result.inferred_type == "float64"


def test_sandbox_resolve_expr_via_resolver():
    # panel_data 路径内部用 FeatureResolver.resolve_expr 解析特征名。
    panel = _make_panel()
    resolver = FeatureResolver(panel)
    resolved = resolver.resolve_expr("skewness_20 - ema_20")
    assert set(resolved.resolved_names) == {"skewness_20", "ema_20"}


# --- FactChecker 收紧特征名校验 ---

def test_fact_checker_rejects_unknown_feature():
    checker = FactChecker()
    result = checker.check_data_observability(
        _make_narrative(), "madeup_feature - ema_20"
    )
    assert not result.ok


def test_fact_checker_accepts_registered_feature():
    checker = FactChecker()
    result = checker.check_data_observability(
        _make_narrative(), "skewness_20 - ema_20"
    )
    assert result.ok


def test_fact_checker_feature_only_expression():
    # 只引用特征、不引用原始字段的表达式也应通过（v5.6 放宽）。
    checker = FactChecker()
    result = checker.check_data_observability(
        _make_narrative(), "zscore(skewness_20)"
    )
    assert result.ok
