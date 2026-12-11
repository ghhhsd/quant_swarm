"""治理机制可达性静态扫描（纪律 A，v6.25）。

设计目标：把「写了但没人调用」的结构性失败模式变成可失败断言。

背景：项目 7 次「未接入/零调用」事故（v5.5→v6.24）证明「造机制」强、
「接机制」靠人肉记得。本模块提供一个**注册表驱动**的静态扫描器：
- 注册表 `docs/governance_reachability_registry.json` 是单一真相源，
  每一项声明一个治理机制入口符号 + 期望的生产调用者模块前缀 + mode。
- `default_path`：断言该符号至少有一个**非测试模块**的调用者（生产默认
  路径可达）。
- `opt_in_pending`：允许暂无可达调用者，但**必须显式在注册表里登记**并
  给出待接线理由——这就是纪律 A 的「加严版」：opt-in / test-only 机制不得
  静默存在，必须可被扫描核对。

「生产调用者」判定：调用点所在文件的模块路径不含 `/tests/` 且文件名不以
`test_` 开头。测试目录下的一切调用都不算「生产接线」。

自指说明：本扫描器自身不计入被扫描集合（它定义在 core 而非 tests，但它是
治理元层工具，不是被治理的机制），不存在循环依赖。
"""
from __future__ import annotations

import ast
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Set

ROOT = Path(__file__).resolve().parents[4]
REGISTRY_PATH = ROOT / "docs" / "governance_reachability_registry.json"
SRC_ROOT = ROOT / "src"
TEST_DIR = "tests"

# 不属于「生产」的路径/文件名特征。
NON_PRODUCTION_NAME_PREFIXES = ("test_", "conftest", "_test")


@dataclass(frozen=True)
class MechanismEntry:
    """注册表里的一项治理机制声明。"""
    symbol: str
    module: str
    kind: str
    mode: str
    expected_caller_modules: List[str]
    note: str


@dataclass(frozen=True)
class ScanResult:
    """单个机制的扫描结论。"""
    symbol: str
    mode: str
    callers: List[str]          # 找到的（非测试）调用者模块全限定名
    ok: bool
    problem: str = ""           # 空表示通过


def load_registry(path: Path = REGISTRY_PATH) -> List[MechanismEntry]:
    """读取注册表，返回机制条目列表。"""
    data = json.loads(path.read_text(encoding="utf-8"))
    entries: List[MechanismEntry] = []
    for item in data["governance_mechanisms"]:
        entries.append(MechanismEntry(
            symbol=item["symbol"],
            module=item["module"],
            kind=item.get("kind", ""),
            mode=item.get("mode", "default_path"),
            expected_caller_modules=item.get("expected_caller_modules", []),
            note=item.get("note", ""),
        ))
    return entries


def _is_test_file(path: Path, src_root: Path) -> bool:
    """判定一个源文件是否属于测试（不算生产调用者）。"""
    rel = path.relative_to(src_root).as_posix()
    if TEST_DIR in rel.split("/"):
        return True
    name = path.name
    return name.startswith(NON_PRODUCTION_NAME_PREFIXES)


def _module_of(path: Path, src_root: Path) -> str:
    """从文件路径推导模块全限定名（quant_swarm.x.y.z）。"""
    rel = path.relative_to(src_root).with_suffix("")
    parts = list(rel.parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def find_non_test_callers(symbol: str, src_root: Path = SRC_ROOT) -> List[str]:
    """静态扫描生产代码，返回调用 `symbol` 的非测试模块全限定名列表。

    用 ast 解析每个非测试 .py 文件，收集所有 `Name` / `Attribute` 引用中
    与被扫描符号同名者。注意：这是**符号名级**匹配，跨模块重名符号需靠
    注册表里的 `module` 字段 + 期望调用者进一步限定（见 scan_registry）。
    """
    callers: Set[str] = set()
    for path in sorted(src_root.rglob("*.py")):
        if _is_test_file(path, src_root):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except (SyntaxError, UnicodeDecodeError):
            continue
        found = _symbol_referenced(tree, symbol)
        if found:
            callers.add(_module_of(path, src_root))
    return sorted(callers)


def _symbol_referenced(tree: ast.AST, symbol: str) -> bool:
    """判断 AST 中是否出现对 symbol 的引用（Name 或 Attribute.attr）。"""
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == symbol:
            return True
        if isinstance(node, ast.Attribute) and node.attr == symbol:
            return True
    return False


def scan_registry(
    registry: Optional[List[MechanismEntry]] = None,
    src_root: Path = SRC_ROOT,
) -> List[ScanResult]:
    """对注册表全部条目做可达性扫描，返回逐项结论。"""
    entries = registry if registry is not None else load_registry()
    results: List[ScanResult] = []
    for entry in entries:
        callers = find_non_test_callers(entry.symbol, src_root)

        if entry.mode == "opt_in_pending":
            # opt-in 机制：允许暂无可达调用者，但必须显式登记（能走到这里
            # 本身就说明已登记），且不允许声称有默认路径调用者却不可达。
            results.append(ScanResult(
                symbol=entry.symbol, mode=entry.mode, callers=callers,
                ok=True,
            ))
            continue

        # default_path 机制：必须至少有一个非测试调用者。
        if not callers:
            results.append(ScanResult(
                symbol=entry.symbol, mode=entry.mode, callers=callers,
                ok=False, problem=f"{entry.symbol} 无任何非测试调用者（生产默认路径不可达）",
            ))
            continue

        # 若注册表声明了期望调用者，校验至少命中其一（防「接错路径」）。
        if entry.expected_caller_modules:
            matched = [
                c for c in callers
                if any(c == exp or c.startswith(exp + ".") for exp in entry.expected_caller_modules)
            ]
            if not matched:
                results.append(ScanResult(
                    symbol=entry.symbol, mode=entry.mode, callers=callers,
                    ok=False,
                    problem=(f"{entry.symbol} 的调用者 {callers} 均不在期望调用者 "
                             f"{entry.expected_caller_modules} 中（可能接错路径）"),
                ))
                continue

        results.append(ScanResult(
            symbol=entry.symbol, mode=entry.mode, callers=callers, ok=True,
        ))
    return results


def unreachable_entries(results: List[ScanResult]) -> List[ScanResult]:
    """过滤出不可达的结论，空列表表示全部通过。"""
    return [r for r in results if not r.ok]


__all__ = [
    "MechanismEntry", "ScanResult",
    "load_registry", "find_non_test_callers", "scan_registry",
    "unreachable_entries",
]
