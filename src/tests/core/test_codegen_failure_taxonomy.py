"""CODEGEN_FAILED 可观测细分守卫（Q102）。

口径：失败桶事件名保持单一（不拆事件名，避免字符串分裂）；
只从 error 文本派生 failure_category 标签，纯函数、无副作用。

覆盖：
1. 真机取证的四类 error 原文各归其类；
2. 负向对照：嵌套文本不误归、未知文本归 unknown、常量集封闭；
3. 编排层 payload 确实带上分类字段（不拆事件名）。
"""
import pytest

from qkernel.failure import (
    CODEGEN_FAILURE_CATEGORIES,
    classify_codegen_failure,
)
from qledger import events as flow_events


# ---- 正向：真机取证文本 ----------------------------------------------------
@pytest.mark.parametrize("error, expected", [
    # Q96 取证：DSL 白名单越界（含"LLM 生成的表达式未通过 AST 白名单"前缀）
    (
        "LLM 生成的表达式未通过 AST 白名单（重试后仍失败）: "
        "未声明字段: ml_strategy_congestion_index",
        "dsl_whitelist",
    ),
    # Q95 取证：schema 枚举/类型违规（外层有"LLM 调用失败"前缀，须归 schema）
    (
        "LLM 调用失败: schema 校验失败: "
        "view.'trend' 不在枚举 ['bullish', 'bearish', 'neutral'] 中",
        "schema_validation",
    ),
    (
        "LLM 调用失败: schema 校验失败: evidence.期望 array，实际 str",
        "schema_validation",
    ),
    # Q95/Q99 取证：provider 重试耗尽 / 传输故障
    ("LLM 调用失败: call failed after retries", "provider_transport"),
    ("call failed after retries", "provider_transport"),
    # Q129 seq315 真机取证：DebateAgent bear 回合输出无 JSON 块，
    # DefensiveParser 抛 SchemaViolation("未找到 JSON 块") 后被 base_agent 包装
    ("LLM 调用失败: 未找到 JSON 块", "schema_validation"),
    ("LLM 调用失败: JSON 解析失败: Expecting value", "schema_validation"),
    ("SchemaViolation: 未找到 JSON 块", "schema_validation"),
    # 预算闸门（Q129 seq376/391/406 真机文本）
    ("Token 配额不足：请求 4200，剩余 3166", "budget_exceeded"),
    ("Token 配额不足: daily limit", "budget_exceeded"),
    ("COST_BUDGET_EXCEEDED", "budget_exceeded"),
])
def test_true_positive_categories(error, expected):
    assert classify_codegen_failure(error) == expected


# ---- 负向对照 --------------------------------------------------------------
def test_nested_prefix_does_not_misclassify_schema_as_provider():
    """负向对照：外层"LLM 调用失败"不能压过内层 schema 语义。"""
    error = "LLM 调用失败: schema 校验失败: x.不在枚举 [...] 中"
    assert classify_codegen_failure(error) == "schema_validation"
    assert classify_codegen_failure(error) != "provider_transport"
    # 新增 JSON 解析关键词不得误伤真实传输故障
    assert classify_codegen_failure("LLM 调用失败: call failed after retries") == "provider_transport"
    assert classify_codegen_failure("LLM 调用失败: Event loop is closed") == "provider_transport"


def test_q129_five_real_error_texts_classify_to_actual_roots():
    """Q129 归档 5 条真实 ERROR span 的 error 原文，逐条对齐真实根因。"""
    cases = [
        ("LLM 调用失败: 未找到 JSON 块", "schema_validation"),
        ("LLM 生成的表达式未通过 AST 白名单（重试后仍失败）: 未声明字段: bid_ask_spread_quantile",
         "dsl_whitelist"),
        ("Token 配额不足：请求 4200，剩余 3166", "budget_exceeded"),
        ("Token 配额不足：请求 4276，剩余 1661", "budget_exceeded"),
        ("Token 配额不足：请求 4238，剩余 262", "budget_exceeded"),
    ]
    for error, expected in cases:
        assert classify_codegen_failure(error) == expected


def test_unrecognized_text_falls_back_to_unknown():
    """负向对照：未取证文本不得硬塞进某一类。"""
    assert classify_codegen_failure("some brand new provider-side failure") == "unknown"
    assert classify_codegen_failure("") == "unknown"
    assert classify_codegen_failure(None) == "unknown"


def test_categories_are_closed_set():
    """分类标签必须来自常量集，防字符串分裂。"""
    samples = [
        "call failed after retries", "schema 校验失败: x", "未声明字段: y",
        "COST_BUDGET_EXCEEDED", "something unseen",
    ]
    for s in samples:
        assert classify_codegen_failure(s) in CODEGEN_FAILURE_CATEGORIES
    assert "unknown" in CODEGEN_FAILURE_CATEGORIES


def test_event_name_stays_single():
    """负向对照：不得为细分新造事件名（单一事实源）。"""
    assert flow_events.CODEGEN_FAILED == "codegen_failed"
    assert not hasattr(flow_events, "CODEGEN_FAILED_SCHEMA")
    assert not hasattr(flow_events, "CODEGEN_FAILED_PROVIDER")


def test_payload_carries_category_without_renaming_event():
    """编排层 payload 带分类字段；事件名仍是 codegen_failed（静态取证）。"""
    from pathlib import Path
    src = (Path(__file__).resolve().parents[2] / "qorchestrator" / "orchestrator.py").read_text(encoding="utf-8")
    block = src[src.index("def _l2_agent_coding"):src.index("def _l4_sandbox_and_backtest")]
    assert 'flow_events.CODEGEN_FAILED' in block
    assert '"failure_category"' in block
    assert 'classify_codegen_failure' in block
    # 控制流不变：仍记 0 分 trial、consume_backtest=False。
    assert 'consume_backtest=False' in block
