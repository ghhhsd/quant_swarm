"""
import 前缀迁移脚本（v6.22）：把无前缀顶级包 import 迁移到 quant_swarm. 前缀。

背景：
- 项目包名是 `quant_swarm`（pyproject name="quant-swarm"，git remote quant_swarm.git），
  但历史代码把 `core` / `main_tier` / `candidate_tier` / `ablation` / `orchestration`
  当作顶级包无前缀 import（965+273+47+40+23 ≈ 1216 处）。
- 这导致必须 `cd src/quant_swarm` 才能让这些"顶级包"可解析，且 `.venv/core/`
  下遗留 12 个 0 字节空壳来兜底（import core 解析到空壳而非真包）。
- 本脚本把 `from core.xxx import y` → `from quant_swarm.core.xxx import y`，
  统一为标准 Python 包前缀，从而：
  1. 可从项目根（src/quant_swarm 作为包根）直接 import，无需 cd。
  2. 可删除 `.venv/core/` 空壳，消除解析歧义。

处理形态（全部行首匹配）：
  1. from core.xxx import y        → from quant_swarm.core.xxx import y
  2. from core import y            → from quant_swarm.core import y
  3. from main_tier.xxx import y   → from quant_swarm.main_tier.xxx import y
  4. （同 candidate_tier / ablation / orchestration）
  5. import core.xxx               → import quant_swarm.core.xxx（本项目实际无此形态，防御性支持）
  6. 多行 import（括号续行）只改首行，续行不动。

不处理（正确保留）：
  - 相对 import（`from .xxx`）
  - 已带 quant_swarm. 前缀的 import（幂等）
  - 第三方/标准库 import
  - `from fetch_incremental import ...` / `from build_market_cap import ...`
    （tests/integration 里经 sys.path 引导的 scripts 特例）

用法：
    python scripts/migrate_imports.py            # 实际执行
    python scripts/migrate_imports.py --check    # 只检查，不改文件
"""
import argparse
import re
import sys
from pathlib import Path

# 需要加前缀的"伪顶级包"（quant_swarm 的真实子包）
PACKAGES = ("core", "main_tier", "candidate_tier", "ablation", "orchestration")

# 匹配行首 `from <pkg>[.<sub>...] import ...` 或 `import <pkg>[.<sub>...]`
# 用分组捕获 pkg 与剩余部分，便于精确重建。
FROM_RE = re.compile(
    r"^(?P<indent>[ \t]*)from\s+(?P<pkg>core|main_tier|candidate_tier|ablation|orchestration)"
    r"(?P<sub>(\.[a-zA-Z_][a-zA-Z_0-9]*)*)\s+import\s+(?P<rest>.*)$"
)
IMPORT_RE = re.compile(
    r"^(?P<indent>[ \t]*)import\s+(?P<pkg>core|main_tier|candidate_tier|ablation|orchestration)"
    r"(?P<sub>(\.[a-zA-Z_][a-zA-Z_0-9]*)+)(?P<rest>\s+as\s+.*|\s*)$"
)


def transform_line(line: str) -> str:
    """转换单行 import；无法匹配则原样返回。"""
    m = FROM_RE.match(line)
    if m:
        pkg = m.group("pkg")
        sub = m.group("sub") or ""
        rest = m.group("rest")
        return f"{m.group('indent')}from quant_swarm.{pkg}{sub} import {rest}"

    m = IMPORT_RE.match(line)
    if m:
        pkg = m.group("pkg")
        sub = m.group("sub")
        rest = m.group("rest")
        return f"{m.group('indent')}import quant_swarm.{pkg}{sub}{rest}"

    return line


def process_file(path: Path, check_only: bool) -> int:
    """处理单个 .py 文件，返回改动行数。"""
    try:
        original = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return 0  # 跳过非 UTF-8（罕见）

    lines = original.split("\n")
    changed = 0
    for i, line in enumerate(lines):
        new_line = transform_line(line)
        if new_line != line:
            lines[i] = new_line
            changed += 1

    if changed and not check_only:
        path.write_text("\n".join(lines), encoding="utf-8")
    return changed


def main() -> int:
    ap = argparse.ArgumentParser(description="迁移无前缀顶级包 import 到 quant_swarm. 前缀")
    ap.add_argument("--check", action="store_true", help="只检查，不改文件")
    ap.add_argument("--src", default="src/quant_swarm",
                    help="包根目录（默认 src/quant_swarm）")
    args = ap.parse_args()

    src = Path(args.src).resolve()
    if not src.exists():
        print(f"错误：目录不存在 {src}")
        return 1

    py_files = sorted(src.rglob("*.py"))
    # 排除 __pycache__（rglob 一般不含，但保险）
    py_files = [p for p in py_files if "__pycache__" not in p.parts]

    total_changed = 0
    files_changed = 0
    for p in py_files:
        n = process_file(p, args.check)
        if n:
            files_changed += 1
            total_changed += n
            print(f"{'[check]' if args.check else '[modify]'} {n:4d} 处  {p.relative_to(src.parent)}")

    print(f"\n{'检查到' if args.check else '已修改'} {total_changed} 处 import，"
          f"涉及 {files_changed} 个文件。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
