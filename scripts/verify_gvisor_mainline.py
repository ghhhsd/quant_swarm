"""
主链路 gVisor 端到端验证（在 WSL2 内运行）。

目标：证明「SandboxLayer(docker + gvisor) → Executor → DockerExecutor(runsc)」
这条主链路的因子求值环节，真实跑在 gVisor 的 Sentry 用户态内核里，而非
runc 或进程内 eval。

用法（WSL2 内）：
    cd /mnt/d/softwares/IDE/workSpace/quant_swarm
    PYTHONPATH=src \
        SANDBOX_EXECUTOR_MODE=docker SANDBOX_RUNTIME=gvisor \
        python3 scripts/verify_gvisor_mainline.py

依赖：WSL2 内 python3 + numpy + polars（主链路 import 需要），以及
已注册 runsc 的独立 Docker Engine + 已构建的 quant-sandbox 镜像。
"""
import os
import sys

import numpy as np


def _build_panel():
    """构造一个真实形状的 (T, A) 面板（避免依赖数据源，用合成数据）。"""
    from quant_swarm.core.backtest.panel import PanelData

    rng = np.random.default_rng(42)
    T, A = 60, 8
    returns = rng.normal(0.001, 0.02, size=(T, A))
    volume = rng.uniform(1e6, 1e7, size=(T, A))
    return PanelData(
        fields={"returns": returns, "volume": volume},
        dates=[f"2024-01-{i+1:02d}" for i in range(T)],
        assets=[f"A{j}" for j in range(A)],
        contract_hash="verify-gvisor-mainline",
    )


def main() -> int:
    print("=" * 60)
    print("主链路 gVisor 端到端验证")
    print(f"SANDBOX_EXECUTOR_MODE={os.environ.get('SANDBOX_EXECUTOR_MODE')}")
    print(f"SANDBOX_RUNTIME={os.environ.get('SANDBOX_RUNTIME')}")
    print("=" * 60)

    # 1. 构造 SandboxLayer（docker + gvisor 由环境变量驱动）
    from quant_swarm.main_tier.l4_sandbox.sandbox import SandboxLayer
    from quant_swarm.core.executor import SandboxRuntime, ExecutorMode

    sandbox = SandboxLayer()
    impl = sandbox.executor._impl
    print(f"[1] executor mode = {sandbox.executor.mode.value}")
    # 环境前置断言：subprocess 模式下 impl 无 sandbox_runtime 属性，原先抛
    # AttributeError；改为清晰指引并返回非 0（目标 docker 环境行为零变更）。
    if sandbox.executor.mode != ExecutorMode.DOCKER or not hasattr(impl, "sandbox_runtime"):
        print("[环境不满足] 本脚本验证 gVisor 主链路，须在 WSL2 内以 docker 模式运行：")
        print("  SANDBOX_EXECUTOR_MODE=docker SANDBOX_RUNTIME=gvisor python3 scripts/verify_gvisor_mainline.py")
        print(f"  当前 executor mode = {sandbox.executor.mode.value}（需要 docker）")
        return 1
    print(f"    隔离运行时   = {impl.sandbox_runtime.value}")
    print(f"    docker --runtime = {impl.runtime}")
    assert impl.sandbox_runtime == SandboxRuntime.GVISOR, \
        "未启用 gVisor：SANDBOX_RUNTIME 未生效"

    # 2. 通过主链路执行因子求值（DSL 检查 → 受限环境 → DockerExecutor(runsc)）
    panel = _build_panel()
    panel_fields = panel.fields

    print("\n[2] 主链路求值 ts_mean(returns, 20)")
    result = sandbox.execute("ts_mean(returns, 20)", panel_fields)
    print(f"    ok = {result.ok}")
    print(f"    mode = {result.mode}")
    assert result.ok, f"主链路 gVisor 求值失败: {result.reason}"

    val = np.asarray(result.return_value, dtype=float)
    print(f"    return_value shape = {val.shape}")
    assert val.shape == (60, 8), f"因子值形状错误: {val.shape}"

    # 对照：进程内 eval 的结果应一致（证明隔离求值结果正确，非假跑通）
    from quant_swarm.core.backtest import FactorEvaluator
    plain = FactorEvaluator(panel).evaluate("ts_mean(returns, 20)")
    np.testing.assert_allclose(val, plain, equal_nan=True, rtol=1e-9)
    print("    与进程内 eval 结果一致 ✓")

    # 3. 逃逸拦截验证（同一主链路）
    print("\n[3] 逃逸拦截 __import__('os').system(...)")
    esc = sandbox.execute("__import__('os').system('id')", panel_fields)
    # DSL 层应已拦截（AST 阶段），即便绕过也由沙箱空 builtins 兜底
    print(f"    ok = {esc.ok}（DSL/沙箱应拦截）")
    assert not esc.ok, "逃逸未被拦截！"

    # 4. 铁证：用主链路同一 runtime 配置，实际跑容器读 /proc/version
    #    确认求值跑在 gVisor 的 Sentry 用户态内核，而非 runc/宿主内核。
    print("\n[4] 铁证：容器内 /proc/version")
    import subprocess
    probe = [
        impl.docker_bin, "run", "--rm",
        "--runtime", impl.runtime, "--network", "none",
        "quant-sandbox:latest", "cat", "/proc/version",
    ]
    proc = subprocess.run(probe, capture_output=True, timeout=60)
    kernel = proc.stdout.decode().strip()
    print(f"    {kernel}")
    assert "gvisor" in kernel.lower(), \
        f"未跑在 gVisor 内核上，实际: {kernel}"

    print("\n" + "=" * 60)
    print("✅ 主链路 gVisor 端到端验证通过")
    print("   因子求值真实跑在 gVisor(runsc) 容器内，结果正确且逃逸被拦截")
    print("   铁证：容器内 /proc/version 显示 gVisor Sentry 内核")
    print("=" * 60)
    return 0


if __name__ == "__main__":
    sys.exit(main())
