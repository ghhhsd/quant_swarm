"""主流程编排（研究侧入口：只接受 Panel）。

链 B（多 agent 治理主链）入口：`Orchestrator.run_research_cycle()` 的 12 步
Saga，生产装配见 `scripts/run_agent_cycle.py`。链 A 四入口（run_min_kernel /
run_shadow / run_ablation / run_full）已删除——它们是模板桩统计 demo，
不承载挖掘/回测/晋升治理/自进化（Q65/Q67）。
"""
from quant_swarm.orchestration.run_single_round import run_single_round

__all__ = ["run_single_round"]
