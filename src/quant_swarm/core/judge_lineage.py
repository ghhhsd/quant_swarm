"""兼容 shim：裁判血统真相源已迁至 qverdict.judge_lineage（Q90）。

旧路径 `from quant_swarm.core.judge_lineage import X` 零改动，对象/值同一。

特殊：本 shim 用纯惰性 `__getattr__`（不做 `__dict__` 镜像），因 `core/__init__.py`
急切 re-export 本模块符号，若镜像会立刻加载 qverdict.judge_lineage，而后者顶层
`from quant_swarm.core.config import FrozenThresholds` 会回踩 core 包初始化——
惰性转发把真相源加载推迟到首次属性访问，此时 config 已加载完毕，闭环无循环。
"""
import importlib as _ql_imp

def __getattr__(name):
    return getattr(_ql_imp.import_module("qverdict.judge_lineage"), name)
