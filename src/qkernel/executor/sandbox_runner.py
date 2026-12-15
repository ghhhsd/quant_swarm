"""
容器内自包含沙箱执行脚本（Docker 隔离执行的载荷）。

关键设计：
1. 自包含：不 import host 的 core.* 包——容器内只有 Python + numpy。
   白名单函数（ts_* / rank / zscore / clip 等）在此独立实现，与
   core.executor.env / core.backtest.factor_eval 的实现保持一致。
2. 空 builtins：eval 的 globals 里 __builtins__ 置空，禁用 __import__/
   open/eval/exec。
3. 资源限制：RLIMIT_CPU / RLIMIT_AS 兜底（Unix 容器内生效）。
4. 输入/输出协议：通过 stdin 读一行 JSON（含 code + env 数据），
   执行后向 stdout 打印一行 JSON（含 ok / value / error）。
5. 独立运行：`python sandbox_runner.py < input.json > output.json`。

本脚本在容器内被 `docker run ... python /sandbox/sandbox_runner.py` 调用，
也在 host 侧被 DockerExecutor 读取（作为挂载 payload 或命令片段）。
"""
import json
import signal
import sys


# =============================================================================
# 白名单函数（自包含实现，与 core.backtest.factor_eval 保持一致）
# =============================================================================

def _ts_rolling(x, w, fn):
    import numpy as np
    x = np.asarray(x, dtype=float)
    w = int(w)
    if w <= 0 or w > len(x):
        return np.full(x.shape, np.nan, dtype=float)
    windows = np.lib.stride_tricks.sliding_window_view(x, w, axis=0)
    out = np.full(x.shape, np.nan, dtype=float)
    if fn is _rank_last:
        out[w - 1:] = fn(windows)
    else:
        out[w - 1:] = fn(windows, axis=2)
    return out


def _rank_last(a, axis=None):
    import numpy as np
    last = np.take(a, -1, axis=-1)
    return (a < last[..., None]).sum(axis=-1) / a.shape[-1]


def _cross_rank(x):
    import numpy as np
    return np.apply_along_axis(
        lambda row: (row.argsort().argsort() + 1) / len(row), 1, x)


def _cross_zscore(x):
    import numpy as np
    m = np.nanmean(x, axis=1, keepdims=True)
    s = np.nanstd(x, axis=1, keepdims=True)
    return (x - m) / (s + 1e-9)


def _build_funcs():
    import numpy as np
    return {
        "ts_mean": lambda x, w: _ts_rolling(x, w, np.mean),
        "ts_std": lambda x, w: _ts_rolling(x, w, np.std),
        "ts_sum": lambda x, w: _ts_rolling(x, w, np.sum),
        "ts_max": lambda x, w: _ts_rolling(x, w, np.max),
        "ts_min": lambda x, w: _ts_rolling(x, w, np.min),
        "ts_rank": lambda x, w: _ts_rolling(x, w, _rank_last),
        "abs": np.abs,
        "log": lambda x: np.log(np.abs(x) + 1e-9),
        "sqrt": lambda x: np.sqrt(np.abs(x)),
        "sign": np.sign,
        "clip": lambda x, lo, hi: np.clip(x, lo, hi),
        "rank": _cross_rank,
        "zscore": _cross_zscore,
    }


def _build_globals(env_data: dict):
    """构造受限求值环境（空 builtins + 白名单 + 数据字段）。"""
    import numpy as np

    g = {"__builtins__": {}}
    g.update(_build_funcs())

    for k, v in (env_data or {}).items():
        # 只有数值字段参与因子 DSL 求值；日期/元数据字段（如真实 fused 的
        # announce_date，datetime64→ISO 字符串）无法转 float 且本就不该进求值
        # 环境（DSL 白名单里它们也不是数值因子）。跳过而非抛错，合成数据的
        # 数值字段行为完全不变（Q95）。
        try:
            g[k] = np.asarray(v, dtype=float)
        except (ValueError, TypeError):
            continue

    def _guard(name, *a, **kw):  # pragma: no cover - 仅在逃逸时触发
        raise RuntimeError(f"blocked builtin: {name}")

    g["__builtins__"] = {
        "__import__": lambda *a, **kw: _guard("__import__"),
        "open": lambda *a, **kw: _guard("open"),
        "eval": lambda *a, **kw: _guard("eval"),
        "exec": lambda *a, **kw: _guard("exec"),
        "getattr": lambda *a, **kw: _guard("getattr"),
        "setattr": lambda *a, **kw: _guard("setattr"),
    }
    return g


def run(code: str, env_data: dict):
    """在受限环境求值 code，返回 (ok, value_or_error)。"""
    import numpy as np

    # 资源限制（Unix 容器内生效；Windows host 直接跑本脚本时跳过）
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_CPU, (60, 60))
        mem = 4096 * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
    except (ImportError, ValueError):
        pass

    g = _build_globals(env_data)

    try:
        result = eval(code, g, {})
        value = np.asarray(result, dtype=float)
        return True, value.tolist()
    except Exception as e:  # noqa: BLE001 - 沙箱内任何异常都作为失败返回
        return False, f"{type(e).__name__}: {e}"


def run_batch(codes: list, env_data: dict):
    """在同一受限环境里依次求值多个 code，返回 [{ok, result}, ...]。

    用于批量求值：一次容器/子进程内求值多个表达式，复用环境与进程，
    消除逐因子的容器冷启动开销。
    """
    g = _build_globals(env_data)
    out = []
    for code in codes:
        try:
            result = eval(code, g, {})
            import numpy as np
            value = np.asarray(result, dtype=float)
            out.append({"ok": True, "result": value.tolist()})
        except Exception as e:  # noqa: BLE001
            out.append({"ok": False, "result": f"{type(e).__name__}: {e}"})
    return out


def main():
    # 读取 stdin 的 JSON：{code, env} 或 {codes: [...], env}
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
    except Exception as e:  # noqa: BLE001
        _emit(False, f"input parse error: {e}")
        return

    env_data = payload.get("env", {})

    # v6.18：批量协议（codes 列表）——一次进程内求值多个表达式
    codes = payload.get("codes")
    if isinstance(codes, list):
        results = run_batch(codes, env_data)
        sys.stdout.write(json.dumps({"ok": True, "results": results}))
        sys.stdout.flush()
        return

    code = payload.get("code", "")
    ok, result = run(code, env_data)
    _emit(ok, result)


def _emit(ok, result):
    out = {"ok": bool(ok), "result": result}
    sys.stdout.write(json.dumps(out))
    sys.stdout.flush()


if __name__ == "__main__":
    # 支持两种调用：
    #  1) stdin JSON 协议（Docker 执行）
    #  2) `python sandbox_runner.py '<code>' '<env_json>'`（调试）
    if len(sys.argv) >= 3:
        code = sys.argv[1]
        env_data = json.loads(sys.argv[2])
        ok, result = run(code, env_data)
        print(json.dumps({"ok": ok, "result": result}))
    else:
        main()
