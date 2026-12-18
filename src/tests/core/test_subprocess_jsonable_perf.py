"""P1：SubprocessExecutor._jsonable 数值 ndarray 序列化性能与数值一致性。

正向：数值 ndarray 的 tolist() 与旧逐元素递归结果逐位一致（runner 端再
      np.asarray(dtype=float) 还原，数值零变更）。
负向对照：datetime64 数组仍需逐元素转 ISO 字符串（不能走数值快路径，
          否则 json.dumps 抛 date not serializable）。
"""
import json

import numpy as np

from qkernel.executor.subprocess_executor import SubprocessExecutor as SE


def test_numeric_array_jsonable_bitwise_equivalent():
    """数值数组：快路径结果与逐元素递归结果逐位一致。"""
    rng = np.random.default_rng(7)
    arr = rng.normal(size=(50, 40))
    fast = SE._jsonable(arr)
    # 旧路径等价：对每个元素单独走 _jsonable
    slow = [[SE._jsonable(x) for x in row] for row in arr.tolist()]
    assert fast == slow
    # runner 还原后数值一致
    assert np.array_equal(np.asarray(fast, dtype=float), arr)


def test_numeric_array_avoids_per_element_recursion():
    """性能守卫（确定性）：数值 ndarray 必须走 tolist() 快路径，而非逐元素递归。

    旧实现对 485×5415 数组递归 ~260 万次 `_jsonable`，真机 cProfile 实测占
    433s。这里用调用计数断言数值数组不再逐元素递归——比 wall-clock 计时稳定
    （计时受 CPU 争抢/JIT 影响会 flaky）。
    """
    arr = np.arange(12, dtype=float).reshape(3, 4)
    calls = {"n": 0}
    orig = SE._jsonable

    def counting(item):
        calls["n"] += 1
        return orig(item)

    SE._jsonable = staticmethod(counting)
    try:
        out = orig(arr)  # 顶层调用本身用 orig，避免计数包装干扰快路径内部
        # 快路径内不再递归调用 _jsonable → 计数保持 0
        assert calls["n"] == 0, f"数值 ndarray 仍逐元素递归了 {calls['n']} 次"
        assert isinstance(out, list) and len(out) == 3
    finally:
        SE._jsonable = staticmethod(orig)


def test_datetime_array_still_iso():
    """负向对照：datetime64 数组必须转 ISO 字符串，且 json 可序列化。"""
    arr = np.array(["2024-01-01", "2024-01-02"], dtype="datetime64[D]")
    out = SE._jsonable(arr)
    assert all(isinstance(x, str) for x in out), out
    json.dumps(out)  # 不抛异常
    assert out[0].startswith("2024-01-01")


def test_mixed_env_serialization():
    """混合环境：数值 ndarray + datetime 数组 + 标量，全部可 json 序列化。"""
    env = {
        "close": np.arange(12, dtype=float).reshape(3, 4),
        "dates": np.array(["2024-01-01", "2024-01-02", "2024-01-03"],
                          dtype="datetime64[D]"),
        "n": 5,
        "_hidden": np.ones(100),  # 下划线开头应被 _serialize_env 跳过
    }
    out = SE()._serialize_env(env)
    assert "_hidden" not in out
    json.dumps(out)
    assert np.array_equal(np.asarray(out["close"], dtype=float), env["close"])
