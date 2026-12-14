"""护栏完整性测试（纪律 B，v6.25）。

正向：
1. 负向对照数量只增不减（≥ 单一真相源基线）。
2. 不得存在无理由的 skip/xfail（护栏削弱典型手法）。

负向对照（证明本护栏不是摆设）：
1. 删除一个负向对照 → 数量下降 → 必须被检出。
2. 加一个裸 skip（无理由）→ 必须被检出。
3. 带理由的 skip 不算削弱 → 不得误报。
"""
from pathlib import Path

from quant_swarm.core.observability.guardrail import (
    BASELINE_PATH,
    count_negative_controls,
    find_naked_skips,
    is_negative_control_test,
    load_baseline,
)


def test_negative_control_count_not_decreasing():
    """正向：负向对照数量只增不减（护栏不可被静默削弱）。"""
    baseline = load_baseline()
    current = count_negative_controls()
    assert current >= baseline, (
        f"负向对照数量从 {baseline} 降到 {current}——护栏被削弱。"
        "若是有意删除，须在提交信息留痕并同步降低基线（但不建议）；"
        "若是无意改名/改为普通断言，恢复之。"
    )


def test_no_naked_skip_or_xfail():
    """正向：不得存在无理由的 skip/xfail（裸跳过=断言削弱）。"""
    naked = find_naked_skips()
    assert naked == [], (
        "存在无理由的 skip/xfail，视为护栏削弱：\n"
        + "\n".join(f"  - {n.file}:{n.line} {n.test} ({n.kind})" for n in naked)
    )


# ---------------------------------------------------------------------------
# 负向对照（证明本护栏不是摆设）
# ---------------------------------------------------------------------------

def test_negative_control_detects_decreased_count(tmp_path):
    """负向对照：删一个负向对照 → 数量下降 → 必须被检出。"""
    (tmp_path / "test_keep.py").write_text(
        "def test_negative_control_kept():\n    pass\n", encoding="utf-8"
    )
    before = count_negative_controls(tmp_path)
    assert before == 1
    # 删除后数量归零，模拟"护栏被削弱"
    (tmp_path / "test_keep.py").write_text(
        "def test_plain():\n    pass\n", encoding="utf-8"
    )
    after = count_negative_controls(tmp_path)
    assert after == 0
    assert after < before, "删除负向对照未被检出（数量未下降）"


def test_negative_control_detects_naked_skip(tmp_path):
    """负向对照：加一个无理由 skip → 必须被检出。"""
    (tmp_path / "test_weakened.py").write_text(
        "import pytest\n"
        "def test_was_negative_control():\n"
        "    pytest.skip()\n",  # 无理由，视为削弱
        encoding="utf-8",
    )
    naked = find_naked_skips(tmp_path)
    assert naked, "无理由 skip 未被检出"
    assert naked[0].kind == "skip"


def test_negative_control_allows_reasoned_skip(tmp_path):
    """负向对照：带理由的 skip（环境性）不算削弱，不得误报。"""
    (tmp_path / "test_env.py").write_text(
        "import pytest\n"
        "def test_env_dependent():\n"
        "    pytest.skip('lightgbm 未安装')\n",
        encoding="utf-8",
    )
    assert find_naked_skips(tmp_path) == [], "带理由的环境性 skip 被误报为削弱"


def test_negative_control_marker_detection():
    """负向对照：标记判定本身必须有效（name 约定 + docstring 标记）。"""
    import ast
    src = (
        "def test_negative_control_a():\n    pass\n"
        "def test_b():\n    '''负向对照：xxx'''\n    pass\n"
        "def test_c():\n    pass\n"
    )
    tree = ast.parse(src)
    funcs = [n for n in tree.body if isinstance(n, ast.FunctionDef)]
    assert is_negative_control_test(funcs[0]) is True   # name 约定
    assert is_negative_control_test(funcs[1]) is True   # docstring 标记
    assert is_negative_control_test(funcs[2]) is False  # 普通测试
