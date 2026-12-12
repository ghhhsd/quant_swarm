"""主流程编排（研究侧入口：只接受 Panel）。"""
from quant_swarm.orchestration.run_min_kernel import run_min_kernel
from quant_swarm.orchestration.run_shadow import run_shadow
from quant_swarm.orchestration.run_ablation import run_ablation
from quant_swarm.orchestration.run_full import run_full

__all__ = [
    "run_min_kernel", "run_shadow", "run_ablation", "run_full",
]
