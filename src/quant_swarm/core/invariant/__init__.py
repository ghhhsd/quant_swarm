"""兼容 shim：哈希转发 qledger.hash，不变量机制转发 qverdict.invariant。

Q90 G3 收尾：`hash` 早在 G0a 已是 qledger shim；diff/violation/version/registry
四文件迁入 qverdict 真相源，本包只做旧路径聚合转发（零行为变更）。

保持与旧包相同的**显式 re-export**：`diff` 与子模块同名，惰性聚合会被 import
machinery 写入的同名子模块对象遮蔽，令 `from quant_swarm.core.invariant import
diff` 从函数变成模块（子进程实测）。registry 的 core.config 依赖已在真相源里
改为函数内延迟导入，故此处急切导入不会构成 import 时循环。
"""
from qledger.hash import (
    canonicalize, canonical_json, compute_hash, compute_hash_with_prefix,
)
from qverdict.invariant.diff import diff, DiffResult
from qverdict.invariant.violation import InvariantViolation
from qverdict.invariant.version import InvariantVersion, create_version
from qverdict.invariant.registry import InvariantRegistry

__all__ = [
    "canonicalize", "canonical_json",
    "compute_hash", "compute_hash_with_prefix",
    "diff", "DiffResult",
    "InvariantViolation",
    "InvariantVersion", "create_version",
    "InvariantRegistry",
]
