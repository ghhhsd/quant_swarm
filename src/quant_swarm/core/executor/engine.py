"""
引擎层抽象（v6.15）。

关键设计：
1. 引擎层与隔离层正交解耦：引擎负责「把容器跑起来」，隔离运行时负责
   「容器怎么隔离」（见 runtime.py）。换引擎不换隔离，换隔离不换引擎。
2. EngineBackend 枚举可替换的容器引擎：
   - DOCKER：Docker Engine / Docker Desktop（稳、重）
   - KIRI：libracoder/kiri（Rust 轻量引擎，兼容 docker CLI/Compose/buildx，
     启动 ~2.5ms、常驻 ~15MB，但隔离边界与 runc 同级，共享内核）
   - PODMAN：无守护进程的 OCI 引擎
3. 三者都对外暴露 Docker Engine API 兼容的 CLI，故底层命令构造可复用同一套
   `docker run` 语义；差异仅体现在可执行文件名与可用的 runtime 集合。
4. 安全纪律不变：隔离失败 = 硬失败，不静默降级。引擎层的替换不改变这条
   纪律——它只影响「快 vs 稳」，不影响「隔离强度」。
"""
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional, FrozenSet


class EngineBackend(str, Enum):
    """容器引擎后端。"""
    DOCKER = "docker"
    KIRI = "kiri"
    PODMAN = "podman"


# 各引擎对外暴露的 CLI 可执行名。
# Kiri 通过 `docker context use kiri` 复用 docker CLI，但也可用 `kiri` 原生命令。
_ENGINE_BIN: dict = {
    EngineBackend.DOCKER: "docker",
    EngineBackend.KIRI: "docker",  # kiri 兼容 docker CLI，也可用 "kiri"
    EngineBackend.PODMAN: "podman",
}


@dataclass(frozen=True)
class EngineConfig:
    """引擎层配置。

    backend：引擎后端（docker/kiri/podman）。
    bin：CLI 可执行名；缺省按后端推断。
    """
    backend: EngineBackend = EngineBackend.DOCKER
    bin: Optional[str] = None

    @property
    def cli_bin(self) -> str:
        if self.bin:
            return self.bin
        return _ENGINE_BIN[self.backend]


def engine_bin(backend: EngineBackend) -> str:
    """返回给定引擎的 CLI 可执行名。"""
    return _ENGINE_BIN[backend]
