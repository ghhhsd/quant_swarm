"""护栏完整性静态扫描（纪律 B，v6.25）。

设计目标：把「可失败断言 + 负向对照」的护栏自身变成可失败断言。

背景：项目反复强调「可失败断言 + 负向对照」（README:387/388/392/393），但
断言本身没有防护——把某个 assert 改成 skip、删掉负向对照、或加上 xfail，
全量测试照样全绿。本模块提供一个注册表驱动的护栏扫描器：

1. 负向对照数量只增不减：统计测试树中「负向对照测试」的数量（函数名含
   `negative_control` 或 docstring 含「负向对照」），与单一真相源
   `docs/negative_control_baseline.json` 的 `negative_control_count` 比较，
   数量下降即视为护栏被削弱。
2. 裸 skip/xfail 禁止：任何 `pytest.skip()` / `pytest.xfail()`（含装饰器）
   必须带非空字符串理由；无理由的跳过/预期失败是「断言削弱」的典型手法，
   必须被检出。

「负向对照测试」判定：这是**结构性启发式**，不是逐条登记——因为负向对照
散布在 25+ 文件、48+ 条，逐条人工维护清单本身会变成新的漂移源。用命名
约定 + docstring 标记作为稳定信号，数量只增不减即可守住「不得削弱」的
底线；若要精准追踪某条具体对照，靠 git 留痕而非本扫描器。

自指说明：本扫描器自身与 test_guardrail_integrity.py 中的负向对照不计入
被扫描的「护栏」集合，不存在循环依赖。
"""
from __future__ import annotations

import ast
import json
from dataclasses import dataclass
from pathlib import Path
from typing import List, Tuple

ROOT = Path(__file__).resolve().parents[4]
BASELINE_PATH = ROOT / "docs" / "negative_control_baseline.json"
TESTS_ROOT = ROOT / "src" / "quant_swarm" / "tests"

NEGATIVE_MARKERS = ("negative_control", "负向对照")


@dataclass(frozen=True)
class NakedSkip:
    """一处无理由的 skip/xfail（视为护栏削弱）。"""
    file: str
    line: int
    test: str
    kind: str  # "skip" | "xfail"


def _iter_test_functions(root: Path):
    """遍历测试树，产出 (相对路径, FunctionDef 节点)。"""
    for path in sorted(root.rglob("*.py")):
        if path.name.startswith("__"):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        rel = str(path.relative_to(root)).replace("\\", "/")
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                yield rel, node


def is_negative_control_test(node: ast.AST) -> bool:
    """判定一个测试函数是否负向对照（命名约定或 docstring 标记）。"""
    name = getattr(node, "name", "")
    if any(m in name for m in NEGATIVE_MARKERS):
        return True
    doc = ast.get_docstring(node) or ""
    return any(m in doc for m in NEGATIVE_MARKERS)


def count_negative_controls(root: Path = TESTS_ROOT) -> int:
    """统计负向对照测试数量。"""
    n = 0
    for _, node in _iter_test_functions(root):
        if is_negative_control_test(node):
            n += 1
    return n


def _skip_reason(call: ast.Call) -> str:
    """提取 pytest.skip()/xfail() 的第一个字符串参数作为理由；无则返回空。

    接受纯字符串字面量（`Constant`）与 f-string（`JoinedStr`）两种形式；
    非字符串字面量（变量、表达式）视为无理由——因为「理由」必须是内联可读
    的说明，不能是运行时才求值的裸变量。
    """
    if not call.args:
        return ""
    first = call.args[0]
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        return first.value
    if isinstance(first, ast.JoinedStr):
        return "f-string"
    return ""


def find_naked_skips(root: Path = TESTS_ROOT) -> List[NakedSkip]:
    """找出所有无理由的 skip/xfail（函数调用或装饰器形式）。"""
    found: List[NakedSkip] = []
    for rel, node in _iter_test_functions(root):
        name = node.name
        # 装饰器形式：@pytest.mark.skip / @pytest.mark.xfail
        for dec in node.decorator_list:
            if isinstance(dec, ast.Attribute) and dec.attr in ("skip", "xfail"):
                # 装饰器形式若无参数即无理由
                found.append(NakedSkip(rel, node.lineno, name, dec.attr))
                continue
            if isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute) \
                    and dec.func.attr in ("skip", "xfail"):
                reason = _skip_reason(dec)
                if not reason:
                    found.append(NakedSkip(rel, node.lineno, name, dec.func.attr))
        # 函数调用形式：pytest.skip(...) / pytest.xfail(...) 在函数体内
        for sub in ast.walk(node):
            if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute) \
                    and sub.func.attr in ("skip", "xfail"):
                reason = _skip_reason(sub)
                if not reason:
                    found.append(NakedSkip(rel, sub.lineno, name, sub.func.attr))
    return found


def load_baseline(path: Path = BASELINE_PATH) -> int:
    """读取负向对照数量基线。"""
    data = json.loads(path.read_text(encoding="utf-8"))
    return int(data["negative_control_count"])


__all__ = [
    "NakedSkip",
    "is_negative_control_test",
    "count_negative_controls",
    "find_naked_skips",
    "load_baseline",
]
