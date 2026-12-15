"""qkernel：研究计算包（G2 目标拓扑，Q89/Q90）。

职责：DSL→AST→沙箱、因子求值、组合与成本（设计稿 §3.2）。
strangler 落地（Q90）：cost/backtest/portfolio/dsl/executor/failure 全部迁入，
新包为真相源，旧路径（core.* / main_tier.l1_favor.failure）留薄 shim。

依赖方向：qdata/qpanel/qstats → qledger → qkernel，不得 import 上层 q* 包。
过渡态保留对 `core.features`（特征工程横切辅助，被 core.config 共享）的向下
依赖，不属任何 q* 层。

用 PEP 562 惰性聚合：避免顶层急切 import 触发子包间加载顺序问题
（dsl_checker/executor 经 failure 互依，且 l1_favor/__init__ 急切 re-export
failure——惰性可保证 core 侧先加载完再解析真相源）。
"""
import importlib as _ql_imp

_SUBMODULES = (
    "qkernel.cost", "qkernel.backtest", "qkernel.portfolio",
    "qkernel.dsl", "qkernel.executor", "qkernel.failure",
)

_LAZY: dict[str, str] = {}
for _mod in _SUBMODULES:
    _m = _ql_imp.import_module(_mod)
    for _name in getattr(_m, "__all__", None) or [
        n for n in vars(_m) if not n.startswith("_") and n not in {"annotations"}
    ]:
        _LAZY.setdefault(_name, _mod)

__all__ = list(_LAZY)


def __getattr__(name):
    mod = _LAZY.get(name)
    if mod is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(_ql_imp.import_module(mod), name)
