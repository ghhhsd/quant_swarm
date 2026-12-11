"""版本号单一事实源扫描（纪律 C，v6.25）。

设计目标：把版本号从「三分开的散落硬编码」收敛为「单一真相源 + 互相引用」。

背景：项目版本口径曾三分开——README 设计版本 v6.24 / 主设计最新 §53 v6.23 /
包版本 6.24.0（README:6-10 自己承认是不同口径）。更严重的是**引用滞后**：
README 头部引用主设计文档「§53 / v6.23」时，主设计文档实际已推进到 §56。
本模块提供两个可失败断言：

1. **包版本单一真相源**：`pyproject.toml` 的 `version` 是唯一包版本真相源，
   与 `docs/version_truth.json` 的 `package_version` 对拍一致；禁止代码内
   硬编码包版本号。

2. **设计文档引用不滞后**：README 头部引用主设计文档的章节号/版本时，必须
   与主设计文档真实的最大章节号（`latest_section`）一致。用行内标记
   `CURRENT_VERSION:` 圈定「当前版本声明」，断言其值与真相源一致；不带
   标记的历史版本号（版本演进表、编年史）一律豁免。

自指说明：本模块与 test_version_truth.py 中的负向对照不计入被扫描的
「版本声明」集合，不存在循环依赖。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[4]
TRUTH_PATH = ROOT / "docs" / "version_truth.json"
PYPROJECT_PATH = ROOT / "pyproject.toml"
MAIN_PLAN_PATH = ROOT / "docs" / "factor_mining_implementation_plan.md"
README_PATH = ROOT / "README.md"

MARKER = "CURRENT_VERSION:"
# 匹配 "CURRENT_VERSION: v6.24" 或 "CURRENT_VERSION: §56" 或 "CURRENT_VERSION: 6.24.0"
VERSION_DECL_RE = re.compile(
    re.escape(MARKER) + r"\s*(§?\d+(?:\.\d+)*|v?\d+(?:\.\d+)*)"
)
# 主设计文档的章节标题：## §56 ...
SECTION_RE = re.compile(r"^##\s+§(\d+)\b")


@dataclass(frozen=True)
class VersionDecl:
    """一处带 CURRENT_VERSION: 标记的版本声明。"""
    file: str
    line: int
    value: str  # 标记后的原始版本串（如 "v6.24" / "§56" / "6.24.0"）
    raw: str    # 完整行（用于错误信息）


def load_truth(path: Path = TRUTH_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def read_pyproject_version(path: Path = PYPROJECT_PATH) -> str:
    """读取 pyproject.toml 的 version 字段（唯一包版本真相源）。"""
    text = path.read_text(encoding="utf-8")
    m = re.search(r'^version\s*=\s*"([^"]+)"', text, flags=re.MULTILINE)
    if not m:
        raise ValueError("pyproject.toml 缺少 version 字段")
    return m.group(1)


def latest_section(path: Path = MAIN_PLAN_PATH) -> int:
    """提取主设计文档的最大章节号（§N）。"""
    max_n = 0
    text = path.read_text(encoding="utf-8", errors="replace")
    for line in text.splitlines():
        m = SECTION_RE.match(line.strip())
        if m:
            max_n = max(max_n, int(m.group(1)))
    return max_n


def find_marked_version_decls(root: Path) -> List[VersionDecl]:
    """返回所有带 CURRENT_VERSION: 标记的 (文件, 行号, 值)。"""
    decls: List[VersionDecl] = []
    for path in sorted(root.rglob("*.md")):
        rel = path.relative_to(root).as_posix()
        if any(part in (".workbuddy", ".venv", ".git", "__pycache__", "node_modules")
               for part in Path(rel).parts):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for line_no, line in enumerate(text.splitlines(), start=1):
            m = VERSION_DECL_RE.search(line)
            if m:
                decls.append(VersionDecl(rel, line_no, m.group(1), line.strip()))
    return decls


def _normalize(value: str) -> str:
    """把版本串规整为可比形式，去掉前导 v/§ 与前导零。"""
    s = value.lstrip("v§")
    parts = s.split(".")
    return ".".join(str(int(p)) if p.isdigit() else p for p in parts)


def check_package_version_consistency() -> List[str]:
    """断言 pyproject.toml 版本 == 真相源 package_version。"""
    errors: List[str] = []
    truth = load_truth()
    actual = read_pyproject_version()
    if actual != truth["package_version"]:
        errors.append(
            f"pyproject.toml version={actual!r} != version_truth.json "
            f"package_version={truth['package_version']!r}"
        )
    return errors


def check_design_version_alignment() -> List[str]:
    """断言真相源内 design_version 与 package_version 大版本对齐。"""
    errors: List[str] = []
    truth = load_truth()
    pkg_major = truth["package_version"].split(".")[0]
    design = truth["design_version"].lstrip("v")
    design_major = design.split(".")[0]
    if pkg_major != design_major:
        errors.append(
            f"design_version={truth['design_version']!r} 与 package_version "
            f"={truth['package_version']!r} 大版本不对齐"
        )
    return errors


def check_marked_decls_match_truth(root: Path = ROOT) -> List[str]:
    """断言所有带 CURRENT_VERSION: 标记的版本声明与真相源一致。

    标记值可能引用三种口径之一：包版本（6.24.0）、设计版本（v6.24）、
    章节号（§56）。只要标记值能与真相源任一字段归一化后匹配，即视为一致；
    否则报错。这允许不同位置声明不同口径，但都不得偏离真相源。
    """
    errors: List[str] = []
    truth = load_truth()
    allowed = {
        _normalize(truth["package_version"]),
        _normalize(truth["design_version"]),
        str(truth["latest_section"]),
    }
    decls = find_marked_version_decls(root)
    for d in decls:
        if _normalize(d.value) not in allowed:
            errors.append(
                f"{d.file}:{d.line}: {d.value!r} 不属于真相源允许值 "
                f"{sorted(allowed)} — 当前行: {d.raw[:90]}"
            )
    return errors


__all__ = [
    "VersionDecl",
    "load_truth",
    "read_pyproject_version",
    "latest_section",
    "find_marked_version_decls",
    "check_package_version_consistency",
    "check_design_version_alignment",
    "check_marked_decls_match_truth",
]
