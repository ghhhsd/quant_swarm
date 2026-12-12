"""v5.x 多源特征接入测试：契约扩展 + 特征族 + 机制族映射。

覆盖：
1. DEFAULT_DATA_CONTRACT 新增估值/财报/资金流字段（向后兼容）
2. FEATURE_LIBRARY 新增 valuation/fundamental/capital_flow 三类特征
3. PanelBuilder / FeatureBuilder 对"契约全集、数据子集"的宽容跳过
4. FactChecker 机制族映射（value/fundamental/capital_flow）
"""
import numpy as np
import polars as pl
import pytest

from quant_swarm.core.data import DEFAULT_DATA_CONTRACT, DATA_CONTRACT
from quant_swarm.core.backtest import PanelData
from quant_swarm.core.data import PanelBuilder
from quant_swarm.core.features import (
    FEATURE_LIBRARY, FeatureBuilder,
)
from quant_swarm.main_tier.l1_favor.facts import FactChecker
from quant_swarm.main_tier.l1_favor.narrative import Narrative, Direction, DecayPattern


def _narrative(hid, family, direction=Direction.LONG):
    return Narrative(
        hid=hid, mechanism_family=family, direction=direction,
        conditions=[], decay=DecayPattern.PERSISTENT,
        economic_logic="", falsifiable_statement="",
    )


# =============================================================================
# 1. 契约扩展
# =============================================================================

def test_contract_has_multisource_fields():
    names = set(DEFAULT_DATA_CONTRACT.get_field_names())
    # 估值
    assert {"pb_ratio", "ps_ratio", "ev_ebitda", "dividend_yield"} <= names
    # 财报（含 PIT 披露日）
    assert {"announce_date", "roe", "gross_margin",
            "yoy_revenue_growth"} <= names
    # 资金流
    assert {"northbound_net_flow", "main_net_inflow"} <= names


def test_data_contract_dict_includes_new_fields():
    """DATA_CONTRACT 字段白名单（FactChecker 用）自动含新字段。"""
    assert "pb_ratio" in DATA_CONTRACT
    assert "roe" in DATA_CONTRACT
    assert "northbound_net_flow" in DATA_CONTRACT
    assert DATA_CONTRACT["pb_ratio"] == "float64"


def test_announce_date_is_pit_field():
    """announce_date 必须是 date 类型（PIT 对齐用）。"""
    spec = DEFAULT_DATA_CONTRACT.get_field("announce_date")
    assert spec is not None
    assert spec.dtype == "date"


def test_extension_fields_not_required():
    """扩展字段 required=False，核心价量字段 required=True。"""
    assert DEFAULT_DATA_CONTRACT.get_field("close").required is True
    assert DEFAULT_DATA_CONTRACT.get_field("returns").required is True
    assert DEFAULT_DATA_CONTRACT.get_field("pb_ratio").required is False
    assert DEFAULT_DATA_CONTRACT.get_field("roe").required is False
    assert DEFAULT_DATA_CONTRACT.get_field("northbound_net_flow").required is False


# =============================================================================
# 2. 特征族扩展
# =============================================================================

def test_new_feature_families_present():
    by_type = {}
    for spec in FEATURE_LIBRARY.values():
        by_type.setdefault(spec.feature_type, []).append(spec.name)
    assert "valuation" in by_type
    assert "fundamental" in by_type
    assert "capital_flow" in by_type
    assert "pb_rank_60" in by_type["valuation"]
    assert "roe_rank_60" in by_type["fundamental"]
    assert "northbound_flow_intensity" in by_type["capital_flow"]


def _make_multisource_panel():
    """构造含新增字段的面板。"""
    T, A = 200, 12
    rng = np.random.default_rng(7)
    fields = {
        "returns": rng.normal(0, 0.01, (T, A)),
        "close": np.cumprod(1 + rng.normal(0, 0.01, (T, A)), axis=0) * 100,
        "volume": np.abs(rng.normal(1e6, 2e5, (T, A))),
        "turnover": np.abs(rng.normal(0.01, 0.002, (T, A))),
        "pe_ratio": np.abs(rng.normal(20, 5, (T, A))),
        "market_cap": np.abs(rng.normal(1e10, 2e9, (T, A))),
        "pb_ratio": np.abs(rng.normal(2, 0.5, (T, A))),
        "dividend_yield": np.abs(rng.normal(0.02, 0.005, (T, A))),
        "roe": np.abs(rng.normal(0.15, 0.05, (T, A))),
        "gross_margin": np.abs(rng.normal(0.4, 0.1, (T, A))),
        "yoy_revenue_growth": rng.normal(0.2, 0.3, (T, A)),
        "northbound_net_flow": rng.normal(0, 1e7, (T, A)),
        "main_net_inflow": rng.normal(0, 5e6, (T, A)),
    }
    return PanelData(
        fields=fields,
        dates=[f"d{i}" for i in range(T)],
        assets=[f"A{i:03d}" for i in range(A)],
        contract_hash="test",
    )


def test_valuation_feature_computes():
    panel = _make_multisource_panel()
    fp = FeatureBuilder(panel).build(["pb_rank_60"])
    arr = fp.features["pb_rank_60"]
    assert arr.shape == (200, 12)
    # 横截面分位应落在 [0,1]
    valid = arr[~np.isnan(arr)]
    assert valid.min() >= 0.0
    assert valid.max() <= 1.0


def test_capital_flow_feature_computes():
    panel = _make_multisource_panel()
    fp = FeatureBuilder(panel).build(["northbound_flow_intensity"])
    arr = fp.features["northbound_flow_intensity"]
    assert arr.shape == (200, 12)


def test_feature_skipped_when_field_missing():
    """依赖字段缺失时 build 跳过该特征（不崩溃）。"""
    df_panel = _make_multisource_panel()
    # 移除 pb_ratio
    fields = {k: v for k, v in df_panel.fields.items() if k != "pb_ratio"}
    panel = PanelData(
        fields=fields, dates=df_panel.dates,
        assets=df_panel.assets, contract_hash="test",
    )
    fp = FeatureBuilder(panel).build(["pb_rank_60", "amihud"])
    # pb_rank_60 依赖 pb_ratio（缺失）→ 跳过；amihud 可算
    assert "pb_rank_60" not in fp.features
    assert "amihud" in fp.features


# =============================================================================
# 3. 机制族映射
# =============================================================================

def test_factchecker_value_family_new_fields():
    """value 族应能引用新增估值字段。"""
    checker = FactChecker()
    n = _narrative("h1", "value")
    # 用 pb_ratio（新字段）构造 value 因子，应通过机制对齐
    r = checker.check_mechanism_alignment(n, "pb_ratio / market_cap")
    assert r.ok


def test_factchecker_fundamental_family():
    checker = FactChecker()
    n = _narrative("h2", "fundamental")
    r = checker.check_mechanism_alignment(n, "roe * (1 + yoy_revenue_growth)")
    assert r.ok


def test_factchecker_fundamental_wrong_field_rejected():
    checker = FactChecker()
    n = _narrative("h3", "fundamental")
    # fundamental 族却只用 returns，应被拒
    r = checker.check_mechanism_alignment(n, "returns")
    assert not r.ok


def test_factchecker_data_observability_new_field():
    """data_observability 白名单应识别新增字段。"""
    checker = FactChecker()
    n = _narrative("h4", "capital_flow")
    r = checker.check_data_observability(n, "northbound_net_flow / market_cap")
    assert r.ok
