"""
C3+ 持仓拥挤度测试。

1. 采样降维
2. 相同因子重叠=1
3. 不同因子重叠<1
4. 外部代理单独列
5. flagged 只看内部
6. shadow mode
7. 增量缓存
8. shadow 汇总
"""
import pytest
import numpy as np

from quant_swarm.candidate_tier.c3_plus_crowding import (
    PositionExtractor, InternalOverlapChecker, ExternalProxyExtractor,
    CrowdingGate,
)
from quant_swarm.core.data import generate_synthetic_data
from quant_swarm.core.backtest import PanelBuilder
from quant_swarm.core.event_log import SqliteEventLog


def _make_gate(tmp_path, sample_days=63):
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    df = generate_synthetic_data(300, 50, seed=42)
    panel = PanelBuilder().build(df)
    gate = CrowdingGate(panel, max_internal_overlap=0.70,
                        sample_days=sample_days, event_log=log)
    return gate, panel, log


def test_position_sampling(tmp_path):
    gate, panel, _ = _make_gate(tmp_path, sample_days=63)
    pm = gate.extractor.extract("f1", "ts_mean(returns, 20)")
    assert pm.sample_days == 63
    assert pm.positions.shape == (63, 50)


def test_internal_overlap_identical(tmp_path):
    gate, panel, _ = _make_gate(tmp_path)
    pm = gate.extractor.extract("f1", "ts_mean(returns, 20)")
    sim = gate.internal_checker.cosine_similarity(pm.positions, pm.positions)
    assert abs(sim - 1.0) < 1e-6


def test_internal_overlap_different(tmp_path):
    gate, panel, _ = _make_gate(tmp_path)
    pm1 = gate.extractor.extract("f1", "ts_mean(returns, 20)")
    pm2 = gate.extractor.extract("f2", "1.0 / pe_ratio")
    sim = gate.internal_checker.cosine_similarity(pm1.positions, pm2.positions)
    assert sim < 1.0


def test_external_proxy_separate(tmp_path):
    gate, panel, _ = _make_gate(tmp_path)
    decision = gate.evaluate({
        "f1": "ts_mean(returns, 20)",
        "f2": "1.0 / pe_ratio",
    })
    assert decision.external_proxy.n_metrics > 0
    assert "turnover_q90" in decision.external_proxy.metrics
    assert "不参与约束" in decision.external_proxy.note


def test_flagged_only_internal(tmp_path):
    gate, panel, _ = _make_gate(tmp_path)
    decision = gate.evaluate({
        "f1": "ts_mean(returns, 20)",
        "f2": "ts_mean(returns, 20)",
    })
    assert decision.flagged
    assert decision.internal_overlap.mean_overlap > 0.7


def test_shadow_mode(tmp_path):
    gate, panel, log = _make_gate(tmp_path)
    decision = gate.evaluate({"f1": "ts_mean(returns, 20)"})
    assert decision.shadow
    assert len(log.query("crowding_shadow_decision")) == 1


def test_incremental_cache(tmp_path):
    gate, panel, _ = _make_gate(tmp_path)
    gate.extractor.extract("f1", "ts_mean(returns, 20)")
    gate.extractor.extract("f2", "1.0 / pe_ratio")
    assert gate.extractor.size() == 2

    decision = gate.evaluate_incremental(
        new_fid="f3", new_code="ts_std(returns, 20)",
        existing_fids_codes={"f1": "ts_mean(returns, 20)",
                             "f2": "1.0 / pe_ratio"},
    )
    assert decision.internal_overlap.n_pairs == 2
    assert gate.extractor.size() == 3