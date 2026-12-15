"""DSL 三层检查测试。"""
import pytest

from quant_swarm.core.dsl import DSLChecker
from quant_swarm.core.dsl.ast_layer import check_ast as ast_check
from quant_swarm.core.dsl.semantic_layer import SemanticChecker, SemanticConfig
from quant_swarm.core.dsl.type_inference import TypeInference
from quant_swarm.main_tier.l1_favor.failure import FailureType


def test_ast_blocks_import():
    fields = {"returns", "close", "pe_ratio"}
    result = ast_check("__import__('os')", fields)
    assert not result.ok


def test_ast_blocks_undeclared_field():
    fields = {"returns", "close"}
    result = ast_check("unknown_field * 2", fields)
    assert not result.ok


def test_ast_allows_valid():
    fields = {"returns", "close", "pe_ratio"}
    result = ast_check("ts_mean(returns, 20) - ts_mean(returns, 60)", fields)
    assert result.ok
    assert "ts_mean" in result.used_funcs
    assert "returns" in result.used_fields


def test_semantic_depth_limit():
    checker = SemanticChecker(SemanticConfig(max_nesting_depth=5))
    code = "ts_mean(" * 6 + "returns" + ", 5)" * 6
    result = checker.check(code)
    assert not result.ok
    assert result.violation_type == "depth"


def test_semantic_intermediate_limit():
    checker = SemanticChecker(SemanticConfig(max_intermediate=1e3))
    code = "ts_mean(ts_mean(ts_mean(ts_mean(returns, 5), 5), 5), 5)"
    result = checker.check(code)
    assert not result.ok
    assert result.violation_type == "intermediate"


def test_semantic_scan_pattern():
    checker = SemanticChecker()
    result = checker.check("cross_join(returns, returns)")
    assert not result.ok
    assert result.violation_type == "scan"


def test_type_inference_basic():
    field_types = {
        "returns": "float64", "close": "float64",
        "pe_ratio": "float64", "volume": "float64",
    }
    inference = TypeInference(field_types)
    assert inference.infer("1.0 / pe_ratio").inferred_type == "float64"
    assert inference.infer("returns > 0").inferred_type == "bool"
    assert inference.infer("ts_mean(returns, 20)").inferred_type == "float64"


def test_type_inference_error():
    field_types = {"returns": "float64"}
    inference = TypeInference(field_types)
    assert not inference.infer("unknown * 2").ok
    assert not inference.infer("ts_mean(returns)").ok


def test_contract_layer_type_mismatch():
    checker = DSLChecker()
    result = checker.check("pe_ratio / returns")
    assert result.ok
    result = checker.check("ts_mean(returns, returns)")
    assert not result.ok
    assert result.stage == "contract"
    assert result.failure_type == FailureType.DATA


def test_three_stage_boundary():
    checker = DSLChecker()

    r = checker.check("__import__('os')")
    assert r.stage == "ast"
    assert r.failure_type == FailureType.SYNTAX

    deep = "ts_mean(" * 20 + "returns" + ", 5)" * 20
    r = checker.check(deep)
    assert r.stage in ("semantic", "ast")
    if r.stage == "semantic":
        assert r.failure_type == FailureType.BACKTEST

    r = checker.check("ts_mean(returns, returns)")
    assert r.stage == "contract"
    assert r.failure_type == FailureType.DATA


def test_legit_expressions():
    checker = DSLChecker()
    cases = [
        "ts_mean(returns, 20) - ts_mean(returns, 60)",
        "ts_std(returns, 20)",
        "1.0 / pe_ratio",
        "ts_mean(turnover, 20)",
        "zscore(1.0 / pe_ratio)",
        "rank(returns) - rank(pe_ratio)",
        "returns > 0",
        "clip(returns, -0.1, 0.1)",
    ]
    for code in cases:
        result = checker.check(code)
        assert result.ok, f"{code} 应通过: {result.stage}: {result.reason}"


def test_full_result_dict():
    checker = DSLChecker()
    result = checker.check("ts_mean(returns, 20)")
    d = result.to_dict()
    assert d["ok"]
    assert d["stage"] == "ok"
    assert d["inferred_type"] == "float64"
    assert d["ast"] is not None
    assert d["semantic"] is not None
    assert d["contract"] is not None

def test_dsl_contract_text_covers_full_whitelist():
    """Q96 守卫：符号契约文本必须与 AST 真相源全集恒等（约束真正传达到模型）。

    Q95 真机取证：codegen prompt 手写只列 6 字段+9 特征，而真相源有 13 函数
    + 40 字段（23 基础+17 特征）。模型据此臆造 Skew_24m / bid_ask_spread /
    ts_zscore / diff，9 个假设里 4 个挂在 AST 白名单。此处断言契约文本覆盖
    全部合法符号，且不含臆造符号（负向对照），防止清单再次缩水。
    """
    from qkernel.dsl import ALLOWED_FUNCS, dsl_contract_text
    from qkernel.dsl.functions import ALLOWED_FIELDS, EXTENDED_ALLOWED_FIELDS

    text = dsl_contract_text()
    for func in sorted(ALLOWED_FUNCS):
        assert func in text, f"契约文本缺函数 {func}"
    for field in sorted(ALLOWED_FIELDS):
        assert field in text, f"契约文本缺字段 {field}"
    for feat in sorted(EXTENDED_ALLOWED_FIELDS - ALLOWED_FIELDS):
        assert feat in text, f"契约文本缺特征 {feat}"
    # 负向对照：真机臆造的符号不得出现在"合法清单"里
    for bogus in ("Skew_24m", "bid_ask_spread", "yield_10y_vol", "ts_zscore"):
        assert bogus not in text, f"契约文本误列臆造符号 {bogus}"
    # 确定性：排序固定，两次生成一致（请求指纹稳定，replay 幂等）
    assert dsl_contract_text() == text


def test_codegen_system_contract_injects_full_symbols():
    """Q96 守卫：codegen 的 system 契约必须注入完整符号清单（不再只在 user 层）。"""
    from qagents.l2_agents.codegen import CodegenAgent

    sys_text = CodegenAgent.__new__(CodegenAgent)._system_contract()
    assert "受限 DSL 的合法符号全集" in sys_text
    assert "可用函数（13）" in sys_text
    assert "可用数据字段（23）" in sys_text
    assert CodegenAgent.max_tokens >= 1024, "max_tokens 不足会截断真机 JSON 输出"
