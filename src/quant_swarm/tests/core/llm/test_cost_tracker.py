"""密钥管理与成本追踪测试（v6.6）。"""
import os

import pytest

from quant_swarm.core.llm import (
    PROVIDERS, CostTracker, CostBudgetExceeded, PRICING,
)
from quant_swarm.core.llm.config import check_api_keys, missing_api_keys


# --------------------------------------------------------------------------
# 密钥管理
# --------------------------------------------------------------------------

def test_qwen_uses_dashscope_env_key():
    """qwen 的密钥环境变量名必须对齐 .env 里的 DASHSCOPE_API_KEY。"""
    assert PROVIDERS["qwen"].api_key_env == "DASHSCOPE_API_KEY"


def test_check_api_keys_returns_bool_per_provider():
    """check_api_keys 返回 {provider: bool}，不泄露密钥值。"""
    result = check_api_keys()
    assert set(result.keys()) == set(PROVIDERS.keys())
    assert all(isinstance(v, bool) for v in result.values())


def test_missing_api_keys_respects_env(monkeypatch):
    """missing_api_keys 正确识别缺失的密钥（负向对照：清空后全部缺失）。"""
    for cfg in PROVIDERS.values():
        monkeypatch.delenv(cfg.api_key_env, raising=False)
    missing = missing_api_keys()
    assert set(missing) == set(PROVIDERS.keys())
    # 置一个 key 后，它应从缺失列表消失
    monkeypatch.setenv("DEEPSEEK_API_KEY", "dummy")
    assert "deepseek" not in missing_api_keys()


# --------------------------------------------------------------------------
# 成本追踪
# --------------------------------------------------------------------------

def test_cost_cny_formula():
    """token → 金额：按 (input*ip + output*op)/1M * 汇率。"""
    cost = CostTracker.cost_cny(
        "deepseek", input_tokens=1_000_000, output_tokens=0,
        pricing=PRICING, usd_to_cny=7.0)
    assert cost == pytest.approx(0.27 * 7.0)


def test_cost_cny_distinguishes_input_output():
    """输入/输出单价不同，成本应分别计。"""
    c_in = CostTracker.cost_cny("openai", 1_000_000, 0, PRICING, 7.0)
    c_out = CostTracker.cost_cny("openai", 0, 1_000_000, PRICING, 7.0)
    assert c_in == pytest.approx(2.50 * 7.0)
    assert c_out == pytest.approx(10.00 * 7.0)
    assert c_in != c_out


def test_tracker_accumulates_and_summarizes():
    t = CostTracker(daily_budget_cny=100.0)
    t.record("deepseek", 1_000_000, 0)
    t.record("deepseek", 0, 1_000_000)
    s = t.summary()
    assert s["deepseek"]["calls"] == 2
    assert s["deepseek"]["cost_cny"] == pytest.approx(
        (0.27 + 1.10) * 7.0)


def test_budget_exceeded_raises_and_logs(tmp_path):
    from quant_swarm.core.event_log import SqliteEventLog
    log = SqliteEventLog(str(tmp_path / "events.jsonl"))
    t = CostTracker(daily_budget_cny=1.0, event_log=log)
    # 一次 1M input deepseek = 0.27*7 = 1.89 > 1.0 → 直接超
    with pytest.raises(CostBudgetExceeded):
        t.check("deepseek", 1_000_000, 0, trace_id="t1")
    assert len(log.query("cost_budget_exceeded")) == 1


def test_rollover_resets_daily_budget():
    """跨自然日自动清零预算。"""
    t = CostTracker(daily_budget_cny=10.0)
    t.record("deepseek", 1_000_000, 0)
    assert t.total_spent_today() > 0
    # 模拟跨天：直接改内部 _day 到昨天
    t._day = "2000-01-01"
    assert t.total_spent_today() == 0


def test_unknown_provider_zero_cost():
    """未知 provider 视为零价（观测降级，不阻塞）。"""
    assert CostTracker.cost_cny("nope", 1_000_000, 1_000_000, PRICING) == 0.0
