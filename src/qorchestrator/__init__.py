"""主流程编排（研究侧入口：只接受 Panel）。

链 B（多 agent 治理主链）入口：`Orchestrator.run_research_cycle()` 的 12 步
Saga，生产装配见 `qops.composition_root`（Q91 收编，脚本入口为 shim）。链 A 四入口（run_min_kernel /
run_shadow / run_ablation / run_full）已删除——它们是模板桩统计 demo，
不承载挖掘/回测/晋升治理/自进化（Q65/Q67）。

**显式 re-export（不惰性）**：公开符号 `run_single_round` 与子模块同名，
PEP 562 惰性聚合会让 import  machinery 把子模块对象写到包属性上、遮蔽函数，
改变 `from qorchestrator import run_single_round` 的既有语义。此处保持与旧包
相同的急切 re-export；两种冷启动顺序由 topology 守卫子进程验证。
"""
from qorchestrator.run_single_round import run_single_round

__all__ = ["run_single_round"]
