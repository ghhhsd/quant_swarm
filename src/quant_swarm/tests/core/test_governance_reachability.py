"""治理机制可达性静态扫描测试（纪律 A，v6.25）。

正向：注册表里所有 default_path 机制必须生产可达；opt_in_pending 机制必须
显式登记。
负向对照（证明扫描器不是摆设）：
1. 漂移必须被检出——伪造一个零调用者符号，扫描器必须 fail；
2. 接错路径必须被检出——调用者存在但不在期望调用者列表，必须 fail；
3. 测试-only 不算生产——把调用者放进 tests 目录，扫描器必须判定不可达。
"""
import json
from pathlib import Path

from quant_swarm.core.observability.reachability import (
    REGISTRY_PATH,
    SRC_ROOT,
    MechanismEntry,
    ScanResult,
    find_non_test_callers,
    load_registry,
    scan_registry,
    unreachable_entries,
)


def test_registry_exists_and_non_empty():
    """注册表必须存在且非空，否则护栏被架空。"""
    entries = load_registry()
    assert entries, "治理机制注册表为空，可达性护栏被架空"


def test_all_default_path_mechanisms_reachable():
    """正向：所有 default_path 机制在生产默认路径可达。"""
    results = scan_registry()
    problems = unreachable_entries(results)
    assert problems == [], (
        "以下治理机制生产默认路径不可达：\n"
        + "\n".join(f"  - {p.symbol}: {p.problem}" for p in problems)
    )


def test_opt_in_pending_entries_are_explicit():
    """opt_in_pending 机制必须显式登记且给出待接线理由。"""
    entries = load_registry()
    for e in entries:
        if e.mode == "opt_in_pending":
            assert e.note, f"{e.symbol} 标记为 opt_in_pending 但未给待接线理由"


def test_known_opt_in_mechanisms_are_registered():
    """正向：已知的「待接线」机制不得从注册表消失（防静默删除接线记录）。"""
    symbols = {e.symbol for e in load_registry()}
    # 历史事故 #1 的机制：生产零调用、接线需 N 口径设计定案，必须留痕在册。
    assert "build_prompt_with_learnings" in symbols, (
        "build_prompt_with_learnings 从注册表消失——待接线机制被静默删除"
    )


# ---------------------------------------------------------------------------
# 负向对照
# ---------------------------------------------------------------------------

def test_negative_control_detects_unreachable_symbol(tmp_path):
    """负向对照：零调用者符号必须被检出（证明扫描器不是摆设）。"""
    (tmp_path / "mod.py").write_text(
        "def ghost_guard():\n    return 1\n", encoding="utf-8"
    )
    (tmp_path / "consumer.py").write_text(
        "x = 1  # 无人调用 ghost_guard\n", encoding="utf-8"
    )
    entry = MechanismEntry(
        symbol="ghost_guard", module="mod", kind="守卫",
        mode="default_path", expected_caller_modules=[], note="",
    )
    results = scan_registry([entry], src_root=tmp_path)
    assert unreachable_entries(results), "零调用者符号未被检出"
    assert "无任何非测试调用者" in unreachable_entries(results)[0].problem


def test_negative_control_detects_wrong_path(tmp_path):
    """负向对照：调用者存在但不在期望调用者列表，必须 fail（防接错路径）。"""
    (tmp_path / "mod.py").write_text(
        "def audit():\n    return 1\n", encoding="utf-8"
    )
    (tmp_path / "wrong_consumer.py").write_text(
        "from mod import audit\naudit()\n", encoding="utf-8"
    )
    entry = MechanismEntry(
        symbol="audit", module="mod", kind="对账",
        mode="default_path",
        expected_caller_modules=["correct_consumer"],  # 期望 correct_consumer
        note="",
    )
    results = scan_registry([entry], src_root=tmp_path)
    assert unreachable_entries(results), "接错路径未被检出"
    assert "接错路径" in unreachable_entries(results)[0].problem


def test_negative_control_test_only_is_not_production(tmp_path):
    """负向对照：tests 目录下的调用不算生产接线（防 test-only 假接线）。"""
    (tmp_path / "mod.py").write_text(
        "def gate():\n    return 1\n", encoding="utf-8"
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_mod.py").write_text(
        "from mod import gate\ngate()\n", encoding="utf-8"
    )
    entry = MechanismEntry(
        symbol="gate", module="mod", kind="门控",
        mode="default_path", expected_caller_modules=[], note="",
    )
    results = scan_registry([entry], src_root=tmp_path)
    assert unreachable_entries(results), "test-only 调用被误判为生产接线"
    assert "无任何非测试调用者" in unreachable_entries(results)[0].problem
