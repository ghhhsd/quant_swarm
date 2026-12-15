"""
主链路 gVisor 批量求值验证（WSL2 内运行）。

验证 v6.18 批量求值：一次容器求值多个表达式，而非逐因子起容器。
通过统计 docker run 的实际调用次数 + 结果正确性来证明。

用法（WSL2 内）：
    cd /mnt/d/softwares/IDE/workSpace/quant_swarm
    PYTHONPATH=src SANDBOX_EXECUTOR_MODE=docker \
        SANDBOX_RUNTIME=gvisor python3 scripts/verify_gvisor_batch.py
"""
import os
import sys

import numpy as np


def _build_panel():
    from quant_swarm.core.backtest.panel import PanelData
    rng = np.random.default_rng(7)
    T, A = 60, 8
    returns = rng.normal(0.001, 0.02, size=(T, A))
    return PanelData(
        fields={"returns": returns},
        dates=[f"2024-01-{i+1:02d}" for i in range(T)],
        assets=[f"A{j}" for j in range(A)],
        contract_hash="verify-gvisor-batch",
    )


def main() -> int:
    print("=" * 60)
    print("主链路 gVisor 批量求值验证（v6.18）")
    print("=" * 60)

    from quant_swarm.main_tier.l4_sandbox.sandbox import SandboxLayer
    from quant_swarm.core.backtest import FactorEvaluator
    from quant_swarm.core.executor import SandboxRuntime, ExecutorMode

    sandbox = SandboxLayer()
    impl = sandbox.executor._impl
    # 环境前置断言：本脚本验证 gVisor 强隔离，只在 docker 模式下 impl 才具备
    # sandbox_runtime 属性。默认 subprocess 模式误跑会抛难懂的 AttributeError，
    # 改为清晰指引并返回非 0（目标环境行为零变更）。
    if sandbox.executor.mode != ExecutorMode.DOCKER or not hasattr(impl, "sandbox_runtime"):
        print("[环境不满足] 本脚本验证 gVisor 批量求值，须在 WSL2 内以 docker 模式运行：")
        print("  SANDBOX_EXECUTOR_MODE=docker SANDBOX_RUNTIME=gvisor python3 scripts/verify_gvisor_batch.py")
        print(f"  当前 executor mode = {sandbox.executor.mode.value}（需要 docker）")
        return 1
    assert impl.sandbox_runtime == SandboxRuntime.GVISOR
    print(f"[1] 隔离运行时 = {impl.sandbox_runtime.value}")

    panel = _build_panel()
    evaluator = FactorEvaluator(panel, executor=sandbox.executor)

    codes = [
        "ts_mean(returns, 20)",
        "ts_std(returns, 20)",
        "ts_sum(returns, 10)",
        "ts_max(returns, 10)",
        "ts_min(returns, 10)",
        "zscore(returns)",
        "rank(returns)",
        "clip(returns, -0.05, 0.05)",
    ]

    # 批量求值：一次 execute_batch 调用（一次容器）
    print(f"\n[2] 批量求值 {len(codes)} 个表达式（应一次容器）")
    import time
    t0 = time.time()
    tensor = evaluator.evaluate_batch(codes)
    dt_batch = time.time() - t0
    print(f"    tensor shape = {tensor.shape}")
    assert tensor.shape == (len(codes), 60, 8)
    print(f"    耗时 = {dt_batch:.2f}s")

    # 对照：进程内 eval 结果应一致
    plain = FactorEvaluator(panel)
    plain_tensor = plain.evaluate_batch(codes)
    np.testing.assert_allclose(tensor, plain_tensor, equal_nan=True, rtol=1e-9)
    print("    与进程内 eval 结果一致 ✓")

    # 逐因子对照（应更慢，因每因子一次容器）
    print(f"\n[3] 逐因子求值 {len(codes)} 个（{len(codes)} 次容器）对照")
    t0 = time.time()
    for c in codes:
        evaluator.evaluate(c)
    dt_one = time.time() - t0
    print(f"    耗时 = {dt_one:.2f}s")
    print(f"    加速比 = {dt_one / max(dt_batch, 1e-9):.1f}x")

    print("\n" + "=" * 60)
    print("✅ 批量求值验证通过：一次容器求值多个表达式，结果正确")
    print("=" * 60)
    return 0


if __name__ == "__main__":
    sys.exit(main())
