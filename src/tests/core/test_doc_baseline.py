"""文档测试基线一致性护栏（v6.25 续）。

设计：
- 单一真相源：`docs/test_baseline.json` 的 `passed` 字段。
- 只有**行内显式标记** `CURRENT_BASELINE:` 的数字才是"当前基线声明"，
  必须与真相源一致。不带标记的数字（版本演进表、历史验收记录、编年史）
  一律豁免，保留其历史原值——这是"删减必留痕"在文档层的对应物。
- 负向对照：漂移数字必须被检出；历史数字必须被正确豁免；漏标记必须被检出。

自指说明：本测试文件不计入被断言的文档集合（它是 .py 不是 .md），
新增测试导致的基线变化通过更新真相源与文档收口，不存在循环依赖。
"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
BASELINE_PATH = ROOT / "docs" / "test_baseline.json"

MARKER = "CURRENT_BASELINE:"
DECL_RE = re.compile(re.escape(MARKER) + r"\s*\*{0,2}([\d,]+)\s+passed\b")
ANY_PASSED_RE = re.compile(r"(?<![\d,])([\d,]+)\s+passed\b")
SKIP_DIRS = (".workbuddy", ".venv", ".git", "__pycache__", "node_modules")


def _load_baseline() -> dict:
    return json.loads(BASELINE_PATH.read_text(encoding="utf-8"))


def _markdown_files(root: Path):
    for path in sorted(root.rglob("*.md")):
        rel = path.relative_to(root).as_posix()
        if any(part in SKIP_DIRS for part in Path(rel).parts):
            continue
        yield rel, path


def find_marked_declarations(root: Path) -> list[tuple[str, int, int]]:
    """返回所有带 CURRENT_BASELINE: 标记的 (相对路径, 行号, 数字)。"""
    declarations: list[tuple[str, int, int]] = []
    for rel, path in _markdown_files(root):
        text = path.read_text(encoding="utf-8", errors="replace")
        for line_no, line in enumerate(text.splitlines(), start=1):
            match = DECL_RE.search(line)
            if match:
                declarations.append((rel, line_no, int(match.group(1).replace(",", ""))))
    return declarations


def find_baseline_drift(root: Path, expected: int) -> list[str]:
    """返回与真相源不一致的声明；空列表表示全部一致。"""
    errors: list[str] = []
    for rel, line_no, value in find_marked_declarations(root):
        if value != expected:
            errors.append(f"{rel}:{line_no}: {value} passed != {expected}")
    return errors


def find_unmarked_current_baselines(root: Path) -> list[str]:
    """找出"看起来是当前基线声明、却未打标记"的行，防止静默逃逸。

    判据：同一行出现\"当前基线\"或\"测试基线：\"字样 + passed 数字，
    但不含 CURRENT_BASELINE: 标记。历史演进表（如 v6.24 的 1,010）与
    编年史（全量 pytest N passed）不含这两个前缀词，不会被误报。
    """
    suspects: list[str] = []
    for rel, path in _markdown_files(root):
        text = path.read_text(encoding="utf-8", errors="replace")
        for line_no, line in enumerate(text.splitlines(), start=1):
            if MARKER in line or not ANY_PASSED_RE.search(line):
                continue
            if "当前基线" in line or "测试基线：" in line or "测试基线:" in line:
                suspects.append(f"{rel}:{line_no}: {line.strip()[:90]}")
    return suspects


def test_declared_baselines_match_truth_source():
    """正向：所有带标记的当前基线声明必须与真相源一致。"""
    baseline = _load_baseline()
    declarations = find_marked_declarations(ROOT)
    assert declarations, "没有任何带标记的当前基线声明，护栏被架空"
    assert find_baseline_drift(ROOT, int(baseline["passed"])) == []


def test_negative_control_detects_drifted_declaration(tmp_path):
    """负向对照：数字漂移必须被检出，证明断言不是摆设。"""
    (tmp_path / "README.md").write_text(
        f"{MARKER} **1001 passed / 2 skipped / 0 failed**\n", encoding="utf-8"
    )
    drift = find_baseline_drift(tmp_path, 1000)
    assert drift, "漂移文档未被检出"
    assert "1001 passed != 1000" in drift[0]


def test_negative_control_exempts_history_numbers(tmp_path):
    """负向对照：不带标记的历史数字必须被正确豁免。"""
    (tmp_path / "history.md").write_text(
        "全量 pytest 962 passed / 2 skipped / 0 failed（历史记录）\n"
        "| **v6.24** | 1,010 passed 历史演进 |\n",
        encoding="utf-8",
    )
    assert find_marked_declarations(tmp_path) == []
    assert find_baseline_drift(tmp_path, 1000) == []


def test_negative_control_detects_unmarked_declaration(tmp_path):
    """负向对照：当前基线声明漏打标记必须被检出。"""
    (tmp_path / "README.md").write_text(
        "当前基线：1001 passed / 2 skipped / 0 failed\n", encoding="utf-8"
    )
    suspects = find_unmarked_current_baselines(tmp_path)
    assert suspects, "漏标记的当前基线声明未被检出"


def test_every_current_baseline_is_marked():
    """生产文档不得存在漏标记的当前基线声明。"""
    assert find_unmarked_current_baselines(ROOT) == []
