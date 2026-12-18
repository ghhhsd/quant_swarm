"""
子进程模式（第 2 层：超时 + 资源限制）。

关键设计：
1. 子进程 + 超时：超时兜底。
2. 资源限制（Unix）：RLIMIT_CPU / RLIMIT_AS（在 sandbox_runner 内设置）。
3. 空 builtins + 白名单函数：环境最小化（sandbox_runner 内实现）。
4. 失败归为 BACKTEST（运行时异常）。
5. 不宣称"绝对安全"——子进程仍可访问文件系统（除非在容器内）。

v6.14：复用 sandbox_runner.py（与 DockerExecutor 同一套自包含求值脚本），
修复了旧 wrapper 的两个缺陷——(1) eval 后丢弃结果只打印 EXEC_OK；
(2) 依赖 host 的 core.executor.env import 且不注入 env_globals 数据。
现在 subprocess 与 docker 两条路径的求值逻辑完全一致，结果可互相印证。
"""
import json
import os
import subprocess
import sys
import tempfile
import time
from typing import Optional, Dict, Any

from qkernel.executor.result import ExecutorResult
from qkernel.failure import FailureType

_SANDBOX_RUNNER = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "sandbox_runner.py")


class SubprocessExecutor:
    """
    子进程执行器（开发/测试用）。

    生产环境请用 DockerExecutor。
    """

    mode = "subprocess"

    def __init__(self,
                 timeout_s: float = 30.0,
                 max_memory_mb: int = 4096,
                 max_cpu_seconds: int = 60):
        self.timeout_s = timeout_s
        self.max_memory_mb = max_memory_mb
        self.max_cpu_seconds = max_cpu_seconds

    def execute(self, code: str,
                env_globals: Optional[Dict[str, Any]] = None) -> ExecutorResult:
        if env_globals is None:
            return ExecutorResult(
                ok=False, mode=self.mode,
                reason="env_globals 不能为空（必须先通过 RestrictedEnv）",
                failure_type=FailureType.BACKTEST,
            )

        payload = self._build_input_payload(code, env_globals)
        return self._run(payload)

    def execute_batch(self, codes: list,
                      env_globals: Optional[Dict[str, Any]] = None
                      ) -> ExecutorResult:
        """批量求值多个表达式（v6.18：一次子进程求值，复用环境与进程）。

        return_value 为 list[ndarray|None]，与 codes 一一对应。
        """
        if env_globals is None:
            return ExecutorResult(
                ok=False, mode=self.mode,
                reason="env_globals 不能为空（必须先通过 RestrictedEnv）",
                failure_type=FailureType.BACKTEST,
            )
        env_data = self._serialize_env(env_globals)
        payload = {"codes": list(codes), "env": env_data}
        return self._run(payload)

    def _run(self, payload: Dict) -> ExecutorResult:
        start = time.time()
        try:
            proc = subprocess.run(
                [sys.executable, _SANDBOX_RUNNER],
                input=json.dumps(payload),
                capture_output=True,
                text=True,
                timeout=self.timeout_s + 2,
            )
        except subprocess.TimeoutExpired:
            return ExecutorResult(
                ok=False, mode=self.mode,
                reason=f"执行超时（{self.timeout_s}s）",
                failure_type=FailureType.BACKTEST,
                duration_s=time.time() - start,
                timed_out=True,
            )
        duration = time.time() - start

        stdout = (proc.stdout or "").strip()
        stderr = (proc.stderr or "")[:500]

        if proc.returncode != 0:
            return ExecutorResult(
                ok=False, mode=self.mode,
                reason=f"执行失败: {stderr}",
                failure_type=FailureType.BACKTEST,
                stderr=stderr, duration_s=duration,
            )

        return self._parse_result(stdout, duration)

    @staticmethod
    def _jsonable(item: Any) -> Any:
        """把单个值归一化为 JSON 可序列化形态（Q95 真实 fused 数据）。

        真实 fused 的 ``announce_date`` 是 ``datetime64[D]``，``.tolist()``
        后元素是 ``datetime.date``，直接 ``json.dumps`` 会抛
        ``Object of type date is not JSON serializable``；合成数据用数值日期
        故此前未暴露。此处把 date/datetime 转 ISO 字符串、numpy 标量转 Python
        标量，递归处理嵌套 list。数值字段保持原值，零行为变更。

        Q125/P1 性能修复：旧实现对 ndarray 逐元素递归 ``_jsonable(x)``——
        485×5415 面板 × 9 因子 = 4.25 亿次 Python 递归调用，cProfile 实测占
        真实主链 611s 中的 433s。数值 ndarray 改用 ``.tolist()`` 一次性转换
        （C 层实现，快 ~100x），runner 端 ``np.asarray(v, dtype=float)``
        转回后数值逐位一致；只有 dtype 含 datetime/object 的数组才逐元素
        递归（这类数组是元数据列，元素少或需 ISO 转换）。数值口径零变更。
        """
        import datetime as _dt
        import numpy as np
        if isinstance(item, (_dt.datetime, _dt.date, np.datetime64)):
            return str(item) if isinstance(item, np.datetime64) else item.isoformat()
        if isinstance(item, np.generic):
            return item.item()
        if isinstance(item, np.ndarray):
            # 数值数组：C 层一次性转换，避免逐元素 Python 递归（性能关键路径）。
            if np.issubdtype(item.dtype, np.number) and not np.issubdtype(
                    item.dtype, np.datetime64):
                return item.tolist()
            # datetime/object 数组：元素需 ISO/标量归一化，走递归。
            return [SubprocessExecutor._jsonable(x) for x in item.tolist()]
        if isinstance(item, (list, tuple)):
            return [SubprocessExecutor._jsonable(x) for x in item]
        return item

    def _serialize_env(self, env_globals: Dict[str, Any]) -> Dict:
        """把 env_globals 里的 numpy 数组转成 JSON 可序列化列表。"""
        env_data: Dict[str, Any] = {}
        import numpy as np
        for k, v in env_globals.items():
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
            except Exception:  # noqa: BLE001
                continue
        return env_data

    def _build_input_payload(self, code: str,
                             env_globals: Dict[str, Any]) -> Dict:
        """构造单表达式输入 payload。"""
        return {"code": code, "env": self._serialize_env(env_globals)}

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

        # v6.18：批量协议（顶层 results 列表）。
        if ok and "results" in data:
            import numpy as np
            values = []
            for item in data["results"]:
                if item.get("ok"):
                    values.append(np.asarray(item.get("result"), dtype=float))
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
