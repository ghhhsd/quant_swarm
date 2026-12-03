"""within_skill_intercept_shift 测试。"""
import pytest
from quant_swarm.main_tier.l7_agent_evolution.within_skill_test import (
    within_skill_intercept_shift,
)


def test_no_shift_not_significant():
    """前后均值相同 → 不显著。"""
    before = [1.0] * 30
    after = [1.0] * 30
    r = within_skill_intercept_shift(before, after, mde=0.05)
    assert not r.significant
    assert r.shift == 0.0


def test_large_shift_significant():
    """前后均值差大 → 显著。"""
    before = [0.0] * 30
    after = [1.0] * 30
    r = within_skill_intercept_shift(before, after, mde=0.05)
    assert r.significant
    assert r.shift > 0


def test_shift_below_mde_not_significant():
    """均值差小于 mde → 不显著（经济显著性门）。"""
    before = [0.0] * 30
    after = [0.01] * 30
    r = within_skill_intercept_shift(before, after, mde=0.05)
    assert not r.significant


def test_empty_input_not_significant():
    r = within_skill_intercept_shift([], [1.0] * 30, mde=0.05)
    assert not r.significant