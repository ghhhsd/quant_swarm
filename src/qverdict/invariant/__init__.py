"""Invariant 机制真相源（G3 收尾批，Q90）：diff / violation / version / registry。

哈希原语 `compute_hash/canonicalize/canonical_json` 早在 G0a 已下沉 qledger.hash，
本包不重复承载；registry 组合 qledger 事件与哈希 + 本包四机制，不产分数。

沿用 qverdict 顶层的 PEP 562 惰性聚合：`core.invariant` 旧路径 shim 在
`core/__init__` 急切 re-export 链上，急切导入 registry 会触发
`core.invariant → qverdict.invariant → core.config → core.__init__ →
core.invariant（部分初始化）` 的 import 时循环（与 judge_lineage 同类）。
"""
import importlib as _ql_imp

_LAZY = {
    "diff": "qverdict.invariant.diff",
    "DiffResult": "qverdict.invariant.diff",
    "InvariantViolation": "qverdict.invariant.violation",
    "InvariantVersion": "qverdict.invariant.version",
    "create_version": "qverdict.invariant.version",
    "InvariantRegistry": "qverdict.invariant.registry",
}

__all__ = list(_LAZY)


def __getattr__(name):
    mod = _LAZY.get(name)
    if mod is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(_ql_imp.import_module(mod), name)
