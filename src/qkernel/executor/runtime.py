"""
隔离运行时层抽象（v6.15）。

关键设计：
1. 隔离运行时与引擎层正交：runtime 决定「容器怎么隔离」，引擎决定「谁把
   容器跑起来」（见 engine.py）。
2. SandboxRuntime 枚举隔离强度递进的运行时：
   - RUNC：Docker 默认运行时，共享宿主内核（namespace/cgroup），隔离最弱。
   - GVISOR：runsc，用户态内核（Sentry）拦截 syscall，中等隔离；Linux-only，
     需在 Linux 宿主上注册 runsc（Docker Desktop 无法注册）。
   - FIRECRACKER：微 VM，独立 guest 内核 + 硬件虚拟化，最强隔离；需 KVM。
3. 隔离失败 = 硬失败：requested runtime 在宿主机不可用时，执行器必须显式
   失败，不得静默降级到 runc（防「假跑通」）。
4. Linux-only 约束：GVISOR/FIRECRACKER 均要求真实 Linux 内核。Windows 上仅
   RUNC 可用（经 WSL2/引擎 VM）；强隔离需 WSL2 内独立 Docker Engine 或 Linux
   裸机。
"""
from dataclasses import dataclass
from enum import Enum
from typing import Optional


class SandboxRuntime(str, Enum):
    """隔离运行时（隔离强度递进）。"""
    RUNC = "runc"
    GVISOR = "runsc"  # gVisor 的 OCI runtime 名即 runsc
    FIRECRACKER = "firecracker"


# OCI runtime 名映射：Docker 的 --runtime 参数值。
_RUNTIME_FLAG: dict = {
    SandboxRuntime.RUNC: "runc",
    SandboxRuntime.GVISOR: "runsc",
    SandboxRuntime.FIRECRACKER: "runsc",  # 占位：Firecracker 需 containerd 集成，无直接 docker --runtime
}


@dataclass(frozen=True)
class RuntimeConfig:
    """隔离层配置。

    runtime：隔离运行时。
    require：True 时若该 runtime 在宿主机不可用则硬失败（生产默认 True）；
             False 时允许回退到 runc（仅测试/开发用，需显式声明）。
    """
    runtime: SandboxRuntime = SandboxRuntime.RUNC
    require: bool = True

    @property
    def docker_flag(self) -> str:
        """返回 docker run 的 --runtime 参数值。"""
        return _RUNTIME_FLAG[self.runtime]


def is_linux_only(runtime: SandboxRuntime) -> bool:
    """判断该运行时是否 Linux-only（Windows 上不可用）。"""
    return runtime in (SandboxRuntime.GVISOR, SandboxRuntime.FIRECRACKER)
