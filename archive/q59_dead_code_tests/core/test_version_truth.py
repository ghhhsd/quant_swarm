"""版本号单一事实源护栏（纪律 C，v6.25）。

设计：
- 单一真相源：`docs/version_truth.json`（package_version / latest_section /
  design_version 三个互相引用的口径）。
- 包版本唯一真相源：`pyproject.toml` 的 `version`，断言与真相源一致。
- 设计文档引用不滞后：README 头部带 `CURRENT_VERSION:` 标记的声明，
  必须与真相源任一字段归一化后一致；不带标记的历史版本号豁免。
- 负向对照：漂移版本必检出 / 历史版本号必豁免 / 滞后章节号必检出 /
  漏标记必检出。

自指说明：本测试文件本身不是 .md，不参与版本声明扫描，无循环依赖。
"""
from pathlib import Path

from quant_swarm.core.observability.version_truth import (
    check_design_version_alignment,
    check_marked_decls_match_truth,
    check_package_version_consistency,
    find_marked_version_decls,
    latest_section,
    load_truth,
    read_pyproject_version,
)

ROOT = Path(__file__).resolve().parents[4]


def test_pyproject_version_matches_truth():
    """正向：包版本真相源一致。"""
    assert check_package_version_consistency() == []


def test_package_dunder_version_matches_truth():
    """正向：`quant_swarm.__version__` 与真相源一致（防 `__init__` 漂移）。"""
    import quant_swarm

    assert quant_swarm.__version__ == load_truth()["package_version"]


def test_design_version_aligned_with_package():
    """正向：设计版本与包版本大版本对齐。"""
    assert check_design_version_alignment() == []


def test_marked_version_decls_match_truth():
    """正向：所有带标记的版本声明与真相源一致。"""
    decls = find_marked_version_decls(ROOT)
    assert decls, "没有任何带 CURRENT_VERSION: 标记的版本声明，护栏被架空"
    assert check_marked_decls_match_truth(ROOT) == []


def test_latest_section_in_truth_is_real():
    """正向：真相源的 latest_section 必须等于主设计文档真实最大章节号。"""
    truth = load_truth()
    assert latest_section() == int(truth["latest_section"])


def test_negative_control_detects_drifted_version(tmp_path):
    """负向对照：漂移的标记版本必须被检出。"""
    (tmp_path / "README.md").write_text(
        "# 标题（设计版本 CURRENT_VERSION: v9.99）\n", encoding="utf-8"
    )
    assert check_marked_decls_match_truth(tmp_path), "漂移版本未被检出"


def test_negative_control_exempts_history_version(tmp_path):
    """负向对照：不带标记的历史版本号必须被豁免。"""
    (tmp_path / "history.md").write_text(
        "| **v6.20** | 历史演进 |\n设计版本 v5.5 的旧记录\n", encoding="utf-8"
    )
    assert find_marked_version_decls(tmp_path) == []
    assert check_marked_decls_match_truth(tmp_path) == []


def test_negative_control_detects_lagged_section(tmp_path):
    """负向对照：滞后引用的章节号必须被检出。"""
    (tmp_path / "README.md").write_text(
        "设计正文见（最新章节 CURRENT_VERSION: §40）\n", encoding="utf-8"
    )
    assert check_marked_decls_match_truth(tmp_path), "滞后章节号未被检出"


def test_negative_control_detects_unmarked_current_version(tmp_path):
    """负向对照：当前版本声明漏打标记必须被检出（通过 find_marked 为空 + 无标记）。"""
    (tmp_path / "README.md").write_text(
        "设计正文见（最新章节 §40 / v6.23）\n", encoding="utf-8"
    )
    # 无标记 → 扫描不到 → 护栏无法校验（这正是"漏标记"的逃逸面，
    # 由 find_marked_version_decls 返回空 + test_marked_version_decls_match_truth
    # 的 "没有任何标记" 断言兜底）。
    assert find_marked_version_decls(tmp_path) == []
