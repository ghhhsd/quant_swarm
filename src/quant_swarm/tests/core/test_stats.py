"""统计工具测试。"""
import numpy as np
import pytest

from qledger.trial_counter import SearchBatchCounter
from qstats.deflated_sharpe import deflated_sharpe, expected_max_sharpe
from qstats.bh_fdr import bh_fdr, bh_fdr_from_records
from qstats.pvalue import sharpe_to_pvalue, validate_pvalues
from qstats.result import TrialRecord


def test_trial_counter_batch(tmp_event_log, ):
    counter = SearchBatchCounter(event_log=tmp_event_log)
    counter.record("batch_a", "f1", 0.5, 252)
    counter.record("batch_a", "f2", 0.3, 252)
    counter.record("batch_b", "f3", 0.4, 252)
    assert counter.get_n("batch_a") == 2
    assert counter.get_n("batch_b") == 1
    assert counter.get_n("batch_c") == 0


def test_trial_counter_monotonic(tmp_event_log, ):
    counter = SearchBatchCounter(event_log=tmp_event_log)
    counter.record("batch_a", "f1", 0.5, 252)
    counter.record("batch_a", "f2", 0.3, 252)
    assert counter.get_n("batch_a") == 2
    counter.record("batch_a", "f3", 0.4, 252)
    assert counter.get_n("batch_a") == 3
    counter.record("batch_b", "f4", 0.6, 252)
    assert counter.get_n("batch_a") == 3
    assert counter.get_n("batch_b") == 1


def test_trial_counter_records(tmp_event_log, ):
    counter = SearchBatchCounter(event_log=tmp_event_log)
    counter.record("batch_a", "f1", 0.5, 252)
    counter.record("batch_a", "f2", 0.3, 252)
    records = counter.get_records("batch_a")
    assert len(records) == 2
    assert records[0].trial_index == 1
    assert records[1].trial_index == 2


def test_dsr_n_sensitivity():
    s = 0.5
    dsr_n10 = deflated_sharpe(s, 10, 252).dsr
    dsr_n100 = deflated_sharpe(s, 100, 252).dsr
    dsr_n1000 = deflated_sharpe(s, 1000, 252).dsr
    assert dsr_n10 > dsr_n100 > dsr_n1000


def test_dsr_skew_kurt():
    rng = np.random.default_rng(42)
    normal_returns = rng.normal(0.001, 0.01, 252)
    fat_tail = rng.standard_t(df=3, size=252) * 0.01 + 0.001
    dsr_normal = deflated_sharpe(0.5, 10, 252, returns=normal_returns)
    dsr_fat = deflated_sharpe(0.5, 10, 252, returns=fat_tail)
    assert dsr_normal.skew_kurt_source == "empirical"
    assert dsr_fat.kurt > dsr_normal.kurt


def test_dsr_no_returns_warning():
    result = deflated_sharpe(0.5, 10, 252)
    assert result.skew_kurt_source == "normal_assumption"
    assert "未校正偏度/峰度" in result.note


def test_dsr_edge_cases():
    assert deflated_sharpe(0.5, 0, 252).dsr == 0.0
    assert deflated_sharpe(0.5, 10, 5).dsr == 0.0


def test_expected_max_sharpe():
    assert expected_max_sharpe(1) == 0.0
    assert expected_max_sharpe(100) > expected_max_sharpe(10) > 0


def test_bh_fdr_basic():
    p_values = [0.001, 0.01, 0.5, 0.9]
    result = bh_fdr(p_values, alpha=0.10, batch_id="batch_a")
    assert result.flags[0] and result.flags[1]
    assert not result.flags[2] and not result.flags[3]
    assert result.n_significant == 2


def test_bh_fdr_cross_batch_rejected():
    r1 = TrialRecord("batch_a", "f1", 1, 0.5, 252, 0.0)
    r2 = TrialRecord("batch_b", "f2", 1, 0.3, 252, 0.0)
    with pytest.raises(ValueError) as exc_info:
        bh_fdr_from_records([r1, r2])
    assert "不同批次" in str(exc_info.value)


def test_pvalue_validation():
    validate_pvalues([0.0, 0.5, 1.0])
    with pytest.raises(ValueError):
        validate_pvalues([0.5, 1.5])


def test_sharpe_to_pvalue():
    p_high = sharpe_to_pvalue(2.0, 252)
    p_low = sharpe_to_pvalue(0.1, 252)
    assert p_high < p_low
    assert 0 <= p_high <= 1
    assert 0 <= p_low <= 1


def test_bh_fdr_single_test():
    result = bh_fdr([0.05], alpha=0.10, batch_id="batch_single")
    assert result.n_tests == 1
    assert result.flags == [True]