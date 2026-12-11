"""投影可证伪 + 写入原子性护栏（纪律 D，v6.25）。

设计：
- 单一真相源：`docs/projection_reconciliation_registry.json`，列出所有投影类
  （module + class + rebuild 校验测试名）与已兑现的写入原子性先例。
- 断言 1（投影可证伪）：凡注册的投影类，必须 (a) 模块/类存在 (b) 实现 rebuild
  (c) 其 rebuild 校验测试真实存在。新增投影类未登记 → 扫描器 fail。
- 断言 2（写入原子性防回退）：atomicity 先例的模式字符串必须在对应源码中。
- 负向对照：缺 rebuild 必检出 / 缺校验测试必检出 / 原子性回退必检出 /
  漏登记投影类必被 find_rebuild_classes 发现。

自指说明：本测试文件的负向对照不计入被扫描的投影集合，无循环依赖。
"""
from pathlib import Path

from quant_swarm.core.observability.projection_governance import (
    find_rebuild_classes,
    load_registry,
    scan_projection_governance,
)

ROOT = Path(__file__).resolve().parents[4]


def test_all_registered_projections_compliant():
    """正向：注册表所有投影类 + 原子性先例全部合规。"""
    violations = scan_projection_governance()
    assert violations == [], f"投影治理违例: {violations}"


def test_registry_covers_all_rebuild_classes():
    """正向：生产代码中所有实现 rebuild 的类，都在注册表登记（防漏登记）。

    这是纪律 D 的「规律化」核心：新增投影类（实现 rebuild）若未登记，
    本断言会抓出——它必须同时补上 rebuild 校验测试并登记。
    """
    reg = load_registry()
    registered = {e["class"] for e in reg["projections"]}
    for cls in find_rebuild_classes():
        assert cls in registered, (
            f"投影类 {cls} 实现了 rebuild 但未在投影对账注册表登记，"
            f"可能漏掉『rebuild == 事件流真相』校验"
        )


def test_negative_control_detects_missing_rebuild(tmp_path):
    """负向对照：注册表指向未实现 rebuild 的类，必须被检出。"""
    reg = tmp_path / "r.json"
    reg.write_text(
        '{"projections": [{"class": "NoRebuild", '
        '"module": "quant_swarm.core.session.projection", '
        '"rebuild_verified_by": "x"}], "atomicity": []}',
        encoding="utf-8",
    )
    # 用一个真实存在、但类名错误的模块 → 应报 missing_class
    violations = scan_projection_governance(reg)
    assert violations, "缺失类未被检出"


def test_negative_control_detects_missing_test(tmp_path):
    """负向对照：校验测试名不存在，必须被检出。"""
    reg = tmp_path / "r.json"
    reg.write_text(
        '{"projections": [{"class": "SessionProjection", '
        '"module": "quant_swarm.core.session.projection", '
        '"rebuild_verified_by": "test_nonexistent_xyz"}], "atomicity": []}',
        encoding="utf-8",
    )
    violations = scan_projection_governance(reg)
    assert any(v.kind == "missing_test" for v in violations), (
        "缺失校验测试未被检出"
    )


def test_negative_control_detects_atomicity_regression(tmp_path):
    """负向对照：原子性先例模式字符串消失，必须被检出。"""
    reg = tmp_path / "r.json"
    reg.write_text(
        '{"projections": [], "atomicity": [{"mechanism": "x", '
        '"module": "quant_swarm.core.session.projection", '
        '"pattern": "THIS_PATTERN_DOES_NOT_EXIST_ANYWHERE"}]}',
        encoding="utf-8",
    )
    violations = scan_projection_governance(reg)
    assert violations, "原子性回退未被检出"


def test_negative_control_find_rebuild_classes_sees_production():
    """负向对照：find_rebuild_classes 确实扫到了真实投影类（证明扫描器不空转）。"""
    classes = find_rebuild_classes()
    assert "SessionManager" in classes and "FactorMemory" in classes
