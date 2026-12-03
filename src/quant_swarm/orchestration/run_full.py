"""
完整流程（所有层）。
"""
from quant_swarm.orchestration.run_min_kernel import run_min_kernel
from quant_swarm.orchestration.run_shadow import run_shadow
from quant_swarm.orchestration.run_ablation import run_ablation


def run_full(data_source: str = "synthetic", layout=None):
    """完整流程：最小内核 → shadow → 消融。

    data_source / layout：透传给各阶段（见 run_min_kernel docstring，v5.12）。
    """
    print("=" * 60)
    print("量化科研多 Agent 自主进化系统 — 完整流程")
    print("=" * 60)

    print("\n[阶段 1] 最小内核 + 组合层 PnL")
    print("-" * 60)
    kernel_result = run_min_kernel(data_source=data_source, layout=layout)

    print("\n[阶段 2] 候选层 shadow mode 并行")
    print("-" * 60)
    shadow_result = run_shadow(data_source=data_source, layout=layout)

    print("\n[阶段 3] 消融与可证伪基准")
    print("-" * 60)
    ablation_result = run_ablation(data_source=data_source, layout=layout)

    print("\n" + "=" * 60)
    print("完整流程结束")
    print("=" * 60)

    return {
        "kernel": kernel_result,
        "shadow": shadow_result,
        "ablation": ablation_result,
    }


if __name__ == "__main__":
    run_full()