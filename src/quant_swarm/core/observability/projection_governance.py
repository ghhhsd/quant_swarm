"""投影可证伪 + 写入原子性扫描（纪律 D，v6.25）。

设计目标：把「可失效缓存必须可证伪」从个案（projection_check.py 只覆盖
SessionManager）规律化成可失败断言。

背景：`core/memory/projection_check.py` 的 `verify_projection` 提供「增量投影
与全量重放对账」能力，但只有 SessionManager 有校验测试，其它投影类
（LineageGraph / FactorMemory / SkillProjector / SkillStateMachine /
SkillStateTracker 等）的「rebuild == 事件流真相」校验散落在各测试文件、
无系统性约束。纪律 D 断言：**凡实现 `rebuild` 的投影类，必须有一条
校验『rebuild 结果 == 事件流真相』的测试**，防止未来新增投影类漏接校验。

两个可失败断言：
1. **投影可证伪**：注册表 `docs/projection_reconciliation_registry.json` 列出
   所有投影类（module + class + 校验测试名）。扫描器断言每个投影类——
   (a) 模块与类真实存在；(b) 类真实实现 `rebuild`；(c) 指定的校验测试
   在测试树中真实存在。新增投影类未登记 → fail。
2. **写入原子性**：注册表 `atomicity` 列出已兑现的原子性先例（tmp.replace、
   单临界区），断言其模式字符串仍在对应模块源码中（防回退）。

自指说明：本模块与 test_projection_governance.py 的负向对照不计入被扫描
的投影集合，无循环依赖。
"""
from __future__ import annotations

import ast
import json
from dataclasses import dataclass
from pathlib import Path
from typing import List

ROOT = Path(__file__).resolve().parents[4]
REGISTRY_PATH = ROOT / "docs" / "projection_reconciliation_registry.json"
TESTS_ROOT = ROOT / "src" / "quant_swarm" / "tests"


@dataclass(frozen=True)
class ProjectionViolation:
    """一处投影治理违例。"""
    kind: str          # "missing_module" | "missing_class" | "missing_rebuild" | "missing_test"
    module: str
    cls: str
    detail: str


def load_registry(path: Path = REGISTRY_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _module_file(module: str) -> Path:
    """把模块全限定名映射到源文件路径。"""
    rel = module.replace(".", "/") + ".py"
    return ROOT / "src" / rel


def _class_has_method(tree: ast.AST, cls_name: str, method: str) -> bool:
    """判断模块 AST 中指定类是否定义了指定方法。"""
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == cls_name:
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                        and item.name == method:
                    return True
    return False


def _test_exists(test_name: str) -> bool:
    """判断测试树中是否存在指定测试函数名。"""
    for path in TESTS_ROOT.rglob("test_*.py"):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == test_name:
                return True
    return False


def _pattern_present(module: str, pattern: str) -> bool:
    """判断模块源码中是否包含指定模式字符串（原子性防回退）。"""
    path = _module_file(module)
    if not path.exists():
        return False
    return pattern in path.read_text(encoding="utf-8")


def scan_projection_governance(path: Path = REGISTRY_PATH) -> List[ProjectionViolation]:
    """扫描注册表，返回所有违例；空列表表示全部合规。"""
    reg = load_registry(path)
    violations: List[ProjectionViolation] = []

    for entry in reg.get("projections", []):
        module = entry["module"]
        cls = entry["class"]
        test_name = entry.get("rebuild_verified_by", "")

        mod_path = _module_file(module)
        if not mod_path.exists():
            violations.append(ProjectionViolation(
                "missing_module", module, cls, f"模块不存在: {mod_path}"))
            continue
        try:
            tree = ast.parse(mod_path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError) as e:
            violations.append(ProjectionViolation(
                "missing_module", module, cls, f"模块解析失败: {e}"))
            continue

        if not any(isinstance(n, ast.ClassDef) and n.name == cls
                   for n in ast.walk(tree)):
            violations.append(ProjectionViolation(
                "missing_class", module, cls, f"类 {cls} 不存在于 {module}"))
            continue

        if not _class_has_method(tree, cls, "rebuild"):
            violations.append(ProjectionViolation(
                "missing_rebuild", module, cls, f"类 {cls} 未实现 rebuild"))

        if test_name and not _test_exists(test_name):
            violations.append(ProjectionViolation(
                "missing_test", module, cls,
                f"校验测试 {test_name} 不存在于测试树"))

    for entry in reg.get("atomicity", []):
        module = entry["module"]
        pattern = entry.get("pattern", "")
        if not _pattern_present(module, pattern):
            violations.append(ProjectionViolation(
                "missing_module", module, entry.get("mechanism", ""),
                f"原子性模式 {pattern!r} 不在 {module} 源码中（可能被回退）"))

    return violations


def find_rebuild_classes() -> List[str]:
    """静态扫描生产代码，返回所有实现 rebuild 的类名（用于负向对照：新增
    投影类未登记时应能被发现）。"""
    found: List[str] = []
    src_root = ROOT / "src" / "quant_swarm"
    for path in src_root.rglob("*.py"):
        if "tests" in path.parts:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                if _class_has_method(tree, node.name, "rebuild"):
                    found.append(node.name)
    return sorted(set(found))


__all__ = [
    "ProjectionViolation",
    "load_registry",
    "scan_projection_governance",
    "find_rebuild_classes",
]
