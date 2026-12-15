"""Q59 接线守卫：运维门面从脚本装配收进包内（v2 §7 / 设计稿 §3.4）。

`core/ops/` 此前在唯一生产入口的 import 闭包中不可达（4f/669L 生产零引用）。
本文件钉死它确实被组合根使用：RunContext 收口一次运行、RunCheckpoint 记录
run 级阶段恢复点、CostBenefitFeedback 把成本与产出关联动写决策；三件都必须
在入口源码里可定位，防止"库存在但纪律不生效"再次发生。
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
# Q91：脚本入口已降为 shim，装配事实只在 qops.composition_root 里核验。
ENTRY = ROOT / "src" / "qops" / "composition_root.py"


def test_composition_root_wires_all_ops_facades():
    """静态守卫：三个门面都在入口被构造/调用，不是只躺在包里。"""
    src = ENTRY.read_text(encoding="utf-8")
    tree = ast.parse(src)
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    for facade in ("RunContext", "RunCheckpoint", "CostBenefitFeedback"):
        assert facade in names, f"组合根未构造 {facade}"
    for call in ("close_context", "mark_completed", "evaluate"):
        assert call in attrs | names, f"组合根未调用 {call}"


def test_ops_facades_are_built_after_read_only_barrier():
    """Q87 回归守卫：门面必须持有被写屏障包裹的 event_log。

    修复前的实测失败：RunContext.close() 与 CostBenefitFeedback.evaluate()
    在 READ_ONLY 下各追加 1 条事件（run_context_closed / cost_benefit_feedback），
    因为两者在 `event_log = ReadOnlyEventLog(event_log)` 之前构造，持有原始 log。
    """
    src = ENTRY.read_text(encoding="utf-8")
    barrier = src.index("event_log = ReadOnlyEventLog(event_log)")
    for facade in ("RunContext(runtime_mode", "CostBenefitFeedback(event_log)"):
        assert src.index(facade) > barrier, (
            f"{facade} 在 READ_ONLY 写屏障之前构造，会绕过零 append 纪律")


def test_run_stages_are_production_subset():
    """阶段序列用 PRODUCTION/FULL_RUN 子集，不把 REFLECT 混进一次 full run。"""
    from quant_swarm.core.ops.run_lifecycle import FULL_RUN_STAGES, RunPhase

    assert [p.value for p in FULL_RUN_STAGES] == ["mine", "grade", "promote"]
    assert RunPhase.REFLECT not in FULL_RUN_STAGES
