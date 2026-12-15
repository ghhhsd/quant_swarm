"""qkernel：研究计算包（G2 目标拓扑，Q90）。

职责：DSL→AST→沙箱、因子求值、组合与成本（设计稿 §3.2）。
当前 strangler 进度：cost 子包已落地（零外部依赖纯函数）；backtest/portfolio/
dsl/executor 后续批次迁入。

依赖方向：qdata/qpanel/qstats → qledger → qkernel，不得 import 上层 q* 包。
"""
import importlib as _ql_imp

_LAZY: dict[str, str] = {}

# cost 子包符号（从 qkernel.cost.__all__ 反射，避免手写重复）
_cost = _ql_imp.import_module("qkernel.cost")
for _name in _cost.__all__:
    _LAZY[_name] = "qkernel.cost"

__all__ = list(_LAZY)


def __getattr__(name):
    mod = _LAZY.get(name)
    if mod is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(_ql_imp.import_module(mod), name)
