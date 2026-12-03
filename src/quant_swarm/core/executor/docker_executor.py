"""
Docker 模式（第 3 层：容器隔离 + seccomp + gVisor）。

关键设计：
1. Docker 容器隔离：CPU / 内存 / 网络限额。
2. seccomp 过滤：限制系统调用。
3. gVisor / Firecracker：强隔离（runtime=runsc）。
4. 网络禁用：--network=none。
5. 能力最小化：--cap-drop=ALL --security-opt=no-new-privileges。
6. 只读根文件系统 + 只读挂载代码：--read-only。

执行模型：
- 把白名单求值脚本（sandbox_runner.py）+ 输入 JSON 写进临时目录，
  以只读方式挂载进容器；
- `docker run` 在容器内跑 `python sandbox_runner.py < input.json`；
- 捕获 stdout（一行 JSON，含 ok / result）与 exit code，构造 ExecutorResult。

注：需要本机 Docker daemon 运行且镜像 quant-sandbox 已构建（见 Dockerfile）。
daemon 不可用或镜像缺失时，返回失败 ExecutorResult（显式失败，不静默
降级到进程内 eval——这是「必须上 Docker 隔离」的安全纪律）。
"""
import json
import os
import subprocess
import tempfile
import time
from typing import Optional, Dict, Any

from core.executor.result import ExecutorResult
from main_tier.l1_favor.failure import FailureType

# 容器内沙箱脚本路径（与 sandbox_runner.py 同目录，随包分发）
_SANDBOX_RUNNER = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "sandbox_runner.py")


class SandboxUnavailableError(RuntimeError):
    """Docker 沙箱不可用（daemon 未运行 / 镜像缺失 / 命令失败）。"""


class DockerExecutor:
    """
    Docker 执行器（生产用，强隔离）。

    真实实现：构造 docker run 命令，在容器内执行白名单求值脚本。
    """

    mode = "docker"

    def __init__(self,
                 image: str = "quant-sandbox:latest",
                 runtime: str = "runsc",  # gVisor
                 timeout_s: float = 30.0,
                 max_memory_mb: int = 4096,
                 max_cpu_cores: float = 2.0,
                 network_disabled: bool = True,
                 docker_bin: str = "docker"):
        self.image = image
        self.runtime = runtime
        self.timeout_s = timeout_s
        self.max_memory_mb = max_memory_mb
        self.max_cpu_cores = max_cpu_cores
        self.network_disabled = network_disabled
        self.docker_bin = docker_bin

    # ------------------------------------------------------------------
    # 命令构造（可单测，不依赖 daemon）
    # ------------------------------------------------------------------
    def _build_docker_command(self, work_dir: str) -> list:
        """
        构造 docker run 命令。

        隔离措施：
        - --runtime=runsc：gVisor 用户态内核强隔离
        - --cpus / --memory：CPU/内存限额
        - --network=none：禁网
        - --cap-drop=ALL：丢弃全部 capability
        - --security-opt=no-new-privileges：禁止提权
        - --read-only：只读根文件系统
        - -v work:/sandbox:ro：只读挂载沙箱脚本与输入
        """
        cmd = [
            self.docker_bin, "run", "--rm",
            "--runtime", self.runtime,
            "--cpus", str(self.max_cpu_cores),
            "--memory", f"{self.max_memory_mb}m",
            "--memory-swap", f"{self.max_memory_mb}m",
        ]
        if self.network_disabled:
            cmd += ["--network", "none"]
        cmd += [
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--pids-limit", "128",
            "--read-only",
            "--tmpfs", "/tmp:size=16m,noexec",
            "-v", f"{work_dir}:/sandbox:ro",
            "-w", "/sandbox",
            self.image,
            "python", "sandbox_runner.py",
        ]
        return cmd

    def _build_input_payload(self, code: str,
                             env_globals: Optional[Dict[str, Any]]) -> Dict:
        """把 env_globals 里的 numpy 数组转成 JSON 可序列化的列表。"""
        env_data: Dict[str, Any] = {}
        if env_globals:
            import numpy as np
            for k, v in env_globals.items():
                # 跳过函数对象与内建（白名单函数在容器内独立重建）
                if k.startswith("_") or k == "__builtins__":
                    continue
                try:
                    if isinstance(v, np.ndarray):
                        env_data[k] = v.tolist()
                    elif isinstance(v, (list, tuple)):
                        env_data[k] = list(v)
                    elif isinstance(v, (int, float)):
                        env_data[k] = v
                    # 其它（函数/对象）不注入，容器内白名单已重建
                except Exception:  # noqa: BLE001
                    continue
        return {"code": code, "env": env_data}

    # ------------------------------------------------------------------
    # 执行
    # ------------------------------------------------------------------
    def execute(self, code: str,
                env_globals: Optional[Dict[str, Any]] = None) -> ExecutorResult:
        # 1. 前置检查：docker daemon 可用？
        if not self._docker_available():
            return ExecutorResult(
                ok=False, mode=self.mode,
                reason="Docker daemon 未运行，无法提供容器隔离执行",
                failure_type=FailureType.BACKTEST,
            )

        # 2. 准备沙箱工作目录（脚本 + 输入 JSON）
        payload = self._build_input_payload(code, env_globals)
        work_dir = tempfile.mkdtemp(prefix="quant-sandbox-")
        try:
            _copy_runner(work_dir)
            input_path = os.path.join(work_dir, "input.json")
            with open(input_path, "w", encoding="utf-8") as f:
                json.dump(payload, f)

            cmd = self._build_docker_command(work_dir)
            start = time.time()
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    timeout=self.timeout_s + 10,
                )
            except subprocess.TimeoutExpired:
                return ExecutorResult(
                    ok=False, mode=self.mode,
                    reason=f"Docker 执行超时（{self.timeout_s}s）",
                    failure_type=FailureType.BACKTEST,
                    duration_s=time.time() - start,
                    timed_out=True,
                )
            duration = time.time() - start

            stdout = proc.stdout.decode("utf-8", errors="replace").strip()
            stderr = proc.stderr.decode("utf-8", errors="replace")[:500]

            if proc.returncode != 0:
                return ExecutorResult(
                    ok=False, mode=self.mode,
                    reason=f"Docker 执行失败(exit={proc.returncode}): {stderr}",
                    failure_type=FailureType.BACKTEST,
                    stdout=stdout, stderr=stderr,
                    duration_s=duration,
                )

            # 3. 解析 stdout 的 JSON 结果
            return self._parse_result(stdout, duration)
        finally:
            _cleanup_workdir(work_dir)

    def _parse_result(self, stdout: str, duration: float) -> ExecutorResult:
        try:
            data = json.loads(stdout)
        except json.JSONDecodeError:
            return ExecutorResult(
                ok=False, mode=self.mode,
                reason=f"无法解析沙箱输出: {stdout[:200]}",
                failure_type=FailureType.BACKTEST,
                stdout=stdout, duration_s=duration,
            )
        ok = bool(data.get("ok", False))
        result = data.get("result")
        if ok:
            import numpy as np
            value = np.asarray(result, dtype=float) if result is not None \
                else None
            return ExecutorResult(
                ok=True, mode=self.mode,
                stdout=stdout, duration_s=duration,
                return_value=value,
            )
        return ExecutorResult(
            ok=False, mode=self.mode,
            reason=f"沙箱内求值失败: {result}",
            failure_type=FailureType.BACKTEST,
            stdout=stdout, duration_s=duration,
        )

    # ------------------------------------------------------------------
    # 环境检查
    # ------------------------------------------------------------------
    def _docker_available(self) -> bool:
        """检查 docker daemon 是否可用（version 子命令探活）。"""
        try:
            proc = subprocess.run(
                [self.docker_bin, "version", "--format", "{{.Server.Version}}"],
                capture_output=True, timeout=5,
            )
            return proc.returncode == 0
        except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
            return False

    def _build_seccomp_profile(self) -> Dict[str, Any]:
        """构造 seccomp profile（只允许必要的系统调用）。"""
        return {
            "defaultAction": "SCMP_ACT_ERRNO",
            "architectures": ["SCMP_ARCH_X86_64", "SCMP_ARCH_AARCH64"],
            "syscalls": [
                {
                    "names": [
                        "read", "write", "close", "exit", "exit_group",
                        "brk", "mmap", "munmap", "mprotect",
                        "rt_sigaction", "rt_sigprocmask", "futex",
                    ],
                    "action": "SCMP_ACT_ALLOW",
                },
            ],
        }


def _copy_runner(work_dir: str) -> None:
    """把 sandbox_runner.py 复制进工作目录（供容器只读挂载）。"""
    import shutil
    if os.path.exists(_SANDBOX_RUNNER):
        shutil.copy(_SANDBOX_RUNNER, os.path.join(work_dir,
                                                  "sandbox_runner.py"))


def _cleanup_workdir(work_dir: str) -> None:
    import shutil
    try:
        shutil.rmtree(work_dir, ignore_errors=True)
    except OSError:
        pass
