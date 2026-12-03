"""工具指纹（v6.1）。

光靠 ToolContract.version 不够：version 是人声明的，人会忘记 bump；工具
真实行为取决于实现代码、关键依赖版本、读取的数据快照。任何一项变化都
必须让指纹变化，否则历史上"靠它算出的 Sharpe / IC"再也无法复现——这和
v6.0 里"服务端 model 实际版本进指纹"是同一个教训。
"""
from __future__ import annotations

import hashlib
import inspect
import json
from dataclasses import dataclass
from typing import Any, Dict, Mapping

from quant_swarm.core.tool.contract import ToolContract


def canonical_json(obj: Any) -> str:
    def norm(x: Any) -> Any:
        if isinstance(x, dict):
            return {k: norm(v) for k, v in sorted(x.items())}
        if isinstance(x, (list, tuple)):
            return [norm(v) for v in x]
        return x
    return json.dumps(norm(obj), sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"))


def derive_impl_hash(handler: Any) -> str:
    """最佳努力从 handler 源码推导实现哈希。

    lambda / 内建函数拿不到稳定源码时，回退到 name + qualname 的哈希，
    并在契约文档里要求生产工具显式传 impl_hash（真正的跨进程稳定性由
    显式值保证，回退值只保证同进程内可用）。
    """
    try:
        src = inspect.getsource(handler)
    except (OSError, TypeError):
        src = f"{getattr(handler, '__module__', '')}:" \
              f"{getattr(handler, '__qualname__', repr(handler))}"
    return hashlib.sha256(src.encode()).hexdigest()


@dataclass(frozen=True)
class ToolFingerprint:
    """工具调用指纹（只含确定性输入，不含 trace_id / 时间戳）。"""

    combined_hash: str
    impl_hash: str
    name: str
    version: int

    def to_dict(self) -> Dict[str, Any]:
        return {
            "combined_hash": self.combined_hash,
            "impl_hash": self.impl_hash,
            "name": self.name,
            "version": self.version,
        }


def tool_impl_hash(tool: ToolContract) -> str:
    return tool.impl_hash or derive_impl_hash(tool.handler)


def compute_tool_fingerprint(
    tool: ToolContract,
    args: Mapping[str, Any],
) -> ToolFingerprint:
    """计算工具指纹：声明 version + 实现哈希 + 依赖 + 数据快照 + 参数。"""
    impl = tool_impl_hash(tool)
    payload = {
        "name": tool.name,
        "version": int(tool.version),
        "impl_hash": impl,
        "dependency_versions": dict(tool.dependency_versions),
        "data_snapshot_version": str(tool.data_snapshot_version),
        "args_hash": hashlib.sha256(
            canonical_json(dict(args)).encode()).hexdigest(),
        # purity / replay_policy 是冻结语义的一部分，变化即新行为
        "purity": getattr(tool.purity, "value", str(tool.purity)),
        "replay_policy": getattr(
            tool.replay_policy, "value", str(tool.replay_policy)),
    }
    combined = hashlib.sha256(canonical_json(payload).encode()).hexdigest()
    return ToolFingerprint(
        combined_hash=combined, impl_hash=impl,
        name=tool.name, version=int(tool.version),
    )


__all__ = [
    "ToolFingerprint", "canonical_json", "derive_impl_hash",
    "tool_impl_hash", "compute_tool_fingerprint",
]
