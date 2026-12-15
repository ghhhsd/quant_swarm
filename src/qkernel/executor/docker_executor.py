"""
Docker 模式执行器（第 3 层：容器隔离）。

关键设计（v6.15：引擎与隔离正交解耦）：
1. 引擎层与隔离层分离：本类由 EngineConfig（引擎后端）与 RuntimeConfig
   （隔离运行时）共同驱动，不再把 runtime 写死为 runsc。
2. 容器隔离：CPU / 内存 / 网络限额（--cpus / --memory / --network=none）。
3. 隔离运行时：由 RuntimeConfig 注入（runc / gVisor(runsc) / Firecracker），
   docker 命令的 --runtime 参数由 RuntimeConfig.docker_flag 派生。
4. 能力最小化：--cap-drop=ALL --security-opt=no-new-privileges。
5. 只读根文件系统 + 只读挂载代码：--read-only。
6. 隔离失败 = 硬失败：请求的 runtime 在宿主机不可用时显式失败，绝不静默
   降级到 runc 或进程内 eval（防「假跑通」）。

执行模型：
- 把白名单求值脚本（sandbox_runner.py）+ 输入 JSON 写进临时目录，
  以只读方式挂载进容器；
- `docker run` 在容器内跑 `python sandbox_runner.py < input.json`；
- 捕获 stdout（一行 JSON，含 ok / result）与 exit code，构造 ExecutorResult。

注：需要本机 Docker daemon 运行且镜像 quant-sandbox 已构建（见 Dockerfile）。
daemon 不可用或镜像缺失时，返回失败 ExecutorResult（显式失败，不静默
降级到进程内 eval——这是「必须上强隔离」的安全纪律）。

注（平台约束）：gVisor(runsc) / Firecracker 均 Linux-only。Windows + Docker
Desktop 只能跑 runc；强隔离需在 WSL2 内独立 Docker Engine 或 Linux 裸机上
注册 runsc（见 runtime.is_linux_only）。
"""
import json
import os
import subprocess
import tempfile
import time
from typing import Optional, Dict, Any

from qkernel.executor.result import ExecutorResult
from qkernel.executor.engine import EngineBackend, EngineConfig
from qkernel.executor.runtime import SandboxRuntime, RuntimeConfig
from qkernel.failure import FailureType

# 容器内沙箱脚本路径（与 sandbox_runner.py 同目录，随包分发）
_SANDBOX_RUNNER = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "sandbox_runner.py")


class SandboxUnavailableError(RuntimeError):
    """Docker 沙箱不可用（daemon 未运行 / 镜像缺失 / 命令失败）。"""


class DockerExecutor:
    """
    Docker 执行器（生产用，强隔离）。

    真实实现：构造 docker run 命令，在容器内执行白名单求值脚本。

    v6.15 解耦：
    - engine：引擎后端（docker/kiri/podman），决定用哪个 CLI 跑容器。
    - runtime_config：隔离运行时（runc/gvisor/firecracker），决定容器怎么隔离。
    两者正交，可独立替换。向后兼容：runtime / docker_bin 参数仍可用。
    """

    mode = "docker"

    def __init__(self,
                 image: str = "quant-sandbox:latest",
                 runtime: Optional[str] = None,  # 向后兼容：直接传 OCI runtime 名
                 timeout_s: float = 30.0,
                 max_memory_mb: int = 4096,
                 max_cpu_cores: float = 2.0,
                 network_disabled: bool = True,
                 docker_bin: str = "docker",
                 engine: Optional[EngineConfig] = None,
                 runtime_config: Optional[RuntimeConfig] = None):
        self.image = image
        self.timeout_s = timeout_s
        self.max_memory_mb = max_memory_mb
        self.max_cpu_cores = max_cpu_cores
        self.network_disabled = network_disabled

        # 引擎层：缺省 docker；docker_bin 参数向后兼容（优先 engine.bin）。
        self._engine = engine or EngineConfig(
            backend=EngineBackend.DOCKER, bin=docker_bin)
        self.docker_bin = self._engine.cli_bin

        # 隔离层：缺省 runc（不再默认 runsc——Windows 上 runsc 不可用会导致
        # 生产路径硬失败）。向后兼容：直接传 runtime 字符串时按名构造。
        if runtime_config is not None:
            self._runtime_config = runtime_config
        elif runtime is not None:
            self._runtime_config = RuntimeConfig(
                runtime=SandboxRuntime(runtime), require=True)
        else:
            self._runtime_config = RuntimeConfig(
                runtime=SandboxRuntime.RUNC, require=True)

    @property
    def runtime(self) -> str:
        """OCI runtime 名（--runtime 参数值），向后兼容属性。"""
        return self._runtime_config.docker_flag

    @property
    def engine_backend(self) -> EngineBackend:
        """引擎后端。"""
        return self._engine.backend

    @property
    def sandbox_runtime(self) -> SandboxRuntime:
        """隔离运行时。"""
        return self._runtime_config.runtime

    # ------------------------------------------------------------------
    # 命令构造（可单测，不依赖 daemon）
    # ------------------------------------------------------------------
    def _build_docker_command(self, work_dir: str) -> list:
        """
        构造 docker run 命令。

        隔离措施：
        - --runtime=<runtime>：由 RuntimeConfig 派生（runc / runsc / ...）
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
            "-i",  # 保持 stdin 打开，让 sandbox_runner 从 stdin 读输入
            "-v", f"{work_dir}:/sandbox:ro",
            "-w", "/sandbox",
            self.image,
            "python", "sandbox_runner.py",
        ]
        return cmd

    @staticmethod
    def _jsonable(item: Any) -> Any:
        """归一化单值为 JSON 可序列化形态（与 SubprocessExecutor 同款，Q95）。

        真实 fused ``announce_date`` 为 ``datetime64[D]``，tolist 后元素是
        ``datetime.date``；不归一化则 ``json.dumps`` 失败。合成数据用数值日期
        故此前未暴露。两条执行路径必须共用同一套求值/序列化语义。
        """
        import datetime as _dt
        import numpy as np
        if isinstance(item, (_dt.datetime, _dt.date, np.datetime64)):
            return str(item) if isinstance(item, np.datetime64) else item.isoformat()
        if isinstance(item, np.generic):
            return item.item()
        if isinstance(item, np.ndarray):
            return [DockerExecutor._jsonable(x) for x in item.tolist()]
        if isinstance(item, (list, tuple)):
            return [DockerExecutor._jsonable(x) for x in item]
        return item

    def _serialize_env(self, env_globals: Optional[Dict[str, Any]]) -> Dict:
        """把 env_globals 里的 numpy 数组转成 JSON 可序列化列表。"""
        env_data: Dict[str, Any] = {}
        if env_globals:
            import numpy as np
            for k, v in env_globals.items():
                # 跳过函数对象与内建（白名单函数在容器内独立重建）
                if k.startswith("_") or k == "__builtins__":
                    continue
                try:
                    if isinstance(v, np.ndarray):
                        env_data[k] = self._jsonable(v)
                    elif isinstance(v, (list, tuple)):
                        env_data[k] = self._jsonable(v)
                    elif isinstance(v, (int, float)):
                        env_data[k] = v
                    elif isinstance(v, (np.datetime64,)) or hasattr(v, "isoformat"):
                        env_data[k] = self._jsonable(v)
                    # 其它（函数/对象）不注入，容器内白名单已重建
                except Exception:  # noqa: BLE001
                    continue
        return env_data

    def _build_input_payload(self, code: str,
                             env_globals: Optional[Dict[str, Any]]) -> Dict:
        """构造单表达式输入 payload。"""
        return {"code": code, "env": self._serialize_env(env_globals)}

    def _build_batch_payload(self, codes: list,
                             env_globals: Optional[Dict[str, Any]]) -> Dict:
        """构造批量表达式输入 payload（v6.18：一次容器求值多个表达式）。"""
        return {"codes": list(codes), "env": self._serialize_env(env_globals)}

    # ------------------------------------------------------------------
    # 执行
    # ------------------------------------------------------------------
    def execute(self, code: str,
                env_globals: Optional[Dict[str, Any]] = None) -> ExecutorResult:
        payload = self._build_input_payload(code, env_globals)
        return self._run_container(payload)

    def execute_batch(self, codes: list,
                      env_globals: Optional[Dict[str, Any]] = None
                      ) -> ExecutorResult:
        """批量求值多个表达式（v6.18：一次容器求值，复用环境与进程）。

        返回单个 ExecutorResult，其 return_value 为 list[ndarray]（与输入
        codes 一一对应）。任一表达式失败不影响整体容器成功；单表达式失败
        记录在 return_value 对应位置为 None，由调用方按索引判定。
        """
        payload = self._build_batch_payload(codes, env_globals)
        return self._run_container(payload)

    def _run_container(self, payload: Dict) -> ExecutorResult:
        # 1. 前置检查：docker daemon 可用？
        if not self._docker_available():
            return ExecutorResult(
                ok=False, mode=self.mode,
                reason="Docker daemon 未运行，无法提供容器隔离执行",
                failure_type=FailureType.BACKTEST,
            )

        # 2. 准备沙箱工作目录（脚本 + 输入 JSON）
        work_dir = tempfile.mkdtemp(prefix="quant-sandbox-")
        try:
            # mkdtemp 默认 0700，容器内非 root 用户（Dockerfile 已降权）无法
            # 进入只读挂载的 /sandbox 目录（Errno 13）。改为 0755 让容器非 root
            # 用户可读；脚本/输入文件本身 0644 即可（只读执行，无需执行位）。
            os.chmod(work_dir, 0o755)
            _copy_runner(work_dir)
            input_path = os.path.join(work_dir, "input.json")
            with open(input_path, "w", encoding="utf-8") as f:
                json.dump(payload, f)

            cmd = self._build_docker_command(work_dir)
            start = time.time()
            try:
                proc = subprocess.run(
                    cmd,
                    input=json.dumps(payload).encode("utf-8"),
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

        # v6.18：批量协议（顶层 results 列表）——return_value 为 list[ndarray|None]。
        if ok and "results" in data:
            import numpy as np
            values = []
            for item in data["results"]:
                if item.get("ok"):
                    values.append(
                        np.asarray(item.get("result"), dtype=float))
                else:
                    values.append(None)
            return ExecutorResult(
                ok=True, mode=self.mode,
                stdout=stdout, duration_s=duration,
                return_value=values,
            )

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
